"""Batch 2.1 hardening: the senior statistical engineering audit of the
experimentation engine.

Covers every item the hardening brief calls out for controlled page-group
experiments (pre-treatment balance, page-level/cluster-correlated
variance, premature repeated significance testing) and single-page
observational experiments (explicit non-causal labelling), plus the
"return insufficient evidence rather than an artificial confidence score"
principle applied to the new checks themselves.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from rankseo.experiments.engine import MAX_WINDOW_EXTENSIONS, run_evaluation
from rankseo.experiments.experiments import create_experiment
from rankseo.experiments.metrics import WindowMetrics
from rankseo.experiments.statistics import (
    MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE,
    assess_pretreatment_balance,
    evaluate_controlled_group,
)
from rankseo.models import (
    CANDIDATE_SELECTED,
    DATA_SOURCE_GSC_API,
    DECISION_EXPERIMENT_COMPROMISED,
    DECISION_INSUFFICIENT_EVIDENCE,
    EXPERIMENT_STATUS_EVALUATED,
    MODE_CONTROLLED_GROUP,
    RECOMMENDATION_PUBLISHED,
    VERSION_PUBLISHED,
    MetadataCandidate,
    MetadataVersion,
    OptimisationRecommendation,
    Page,
    SearchPageDaily,
    Site,
    Workspace,
)
from rankseo.security import stable_hash

ORIGIN = "https://stats-audit.rankseo.test"


def _seed_site(session) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Stats audit fixture", slug=f"stats-audit-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Stats audit site", origin=ORIGIN, url_prefix=f"{ORIGIN}/",
        property_key=f"{ORIGIN}/", is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    return site


def _seed_page(session, site: Site, path: str) -> Page:
    page = Page(workspace_id=site.workspace_id, site_id=site.id, url=f"{ORIGIN}{path}", url_path=path)
    session.add(page)
    session.flush()
    return page


def _seed_metrics(session, site: Site, page: Page, *, on_date: date, clicks: int, impressions: int, avg_position: float = 8.0) -> None:
    session.add(
        SearchPageDaily(
            workspace_id=site.workspace_id, site_id=site.id, date=on_date, page_url=page.url, page_url_hash=stable_hash(page.url),
            page_id=page.id, clicks=clicks, impressions=impressions, sum_top_position=avg_position * impressions,
            source=DATA_SOURCE_GSC_API, is_final=True,
        )
    )
    session.flush()


def _seed_version(session, site: Site, page: Page, *, deployed_at: datetime) -> MetadataVersion:
    candidate = MetadataCandidate(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, strategy="primary_keyword_alignment",
        title="New title", description="New description.", score=90.0, confidence="high", hard_failures=[], warnings=[],
        status=CANDIDATE_SELECTED, content_fingerprint=uuid.uuid4().hex[:40],
    )
    session.add(candidate)
    session.flush()
    recommendation = OptimisationRecommendation(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, selected_candidate_id=candidate.id,
        status=RECOMMENDATION_PUBLISHED, quality_score=candidate.score,
    )
    session.add(recommendation)
    session.flush()
    version = MetadataVersion(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, page_url=page.url, page_url_hash=stable_hash(page.url),
        recommendation_id=recommendation.id, candidate_id=candidate.id, version_number=1,
        published_title="New title", published_description="New description.", state=VERSION_PUBLISHED,
        deployed_at=deployed_at,
    )
    session.add(version)
    session.flush()
    return version


def wm(clicks: int, impressions: int, avg_position: float = 8.0) -> WindowMetrics:
    d = date(2026, 1, 1)
    return WindowMetrics(start=d, end=d, clicks=clicks, impressions=impressions, sum_position=avg_position * impressions)


# =========================================================== pre-treatment balance
def test_balanced_baselines_are_not_flagged():
    balanced, note = assess_pretreatment_balance(wm(100, 5000), wm(102, 5000))
    assert balanced is True
    assert "acceptable" in note


def test_materially_different_baselines_are_flagged_imbalanced():
    # Treatment already converts at 2% before anything happened; control
    # converts at 10% — these pages were never comparable.
    balanced, note = assess_pretreatment_balance(wm(100, 5000), wm(500, 5000))
    assert balanced is False
    assert "not comparable" in note


def test_too_few_impressions_skips_the_balance_check_rather_than_guessing():
    balanced, note = assess_pretreatment_balance(wm(1, 10), wm(1, 10))
    assert balanced is True
    assert "not assessed" in note


def test_pretreatment_imbalance_forces_the_experiment_compromised(session):
    """End-to-end: an imbalanced baseline must override whatever the
    difference-in-differences arithmetic alone would have concluded."""
    site = _seed_site(session)
    treatment = _seed_page(session, site, "/treatment")
    control = _seed_page(session, site, "/control")
    version = _seed_version(session, site, treatment, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=treatment, metadata_version=version, experiment_type="title", mode=MODE_CONTROLLED_GROUP, control_page_ids=[control.id])
    session.commit()

    # Treatment starts at a much higher baseline CTR than control — an
    # imbalance that existed *before* the change, so no post-change
    # comparison between them can be trusted.
    _seed_metrics(session, site, treatment, on_date=experiment.baseline_start, clicks=500, impressions=5000)
    _seed_metrics(session, site, treatment, on_date=experiment.observation_start, clicks=550, impressions=5000)
    _seed_metrics(session, site, control, on_date=experiment.baseline_start, clicks=100, impressions=5000)
    _seed_metrics(session, site, control, on_date=experiment.observation_start, clicks=120, impressions=5000)
    session.commit()

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1))
    assert evaluation.decision == DECISION_EXPERIMENT_COMPROMISED
    assert any("pretreatment_imbalance" in f for f in evaluation.contamination_flags)
    assert "pretreatment_balance" in evaluation.evidence


# =========================================================== cluster-robust variance
def test_single_control_page_cannot_reach_high_confidence_even_with_huge_volume():
    treatment_baseline, treatment_observation = wm(50, 50_000), wm(150, 50_000)
    control_baseline, control_observation = wm(50, 50_000), wm(150, 50_000)
    result = evaluate_controlled_group(
        treatment_baseline, treatment_observation, control_baseline, control_observation,
        control_page_deltas=[0.002],  # exactly one control page
    )
    assert result.confidence != "high"


def test_heterogeneous_control_pages_widen_uncertainty_versus_pooling_alone():
    """Senior-review case: three control pages, two flat and one that
    swings wildly between windows for reasons unrelated to the treatment
    page's own change. Pooling their impressions together hides this
    heterogeneity; the between-page estimate must not."""
    treatment_baseline, treatment_observation = wm(500, 50_000), wm(520, 50_000)  # tiny, likely-noise effect
    control_baseline, control_observation = wm(1500, 150_000), wm(1560, 150_000)  # pooled totals across 3 pages

    pooled_only = evaluate_controlled_group(treatment_baseline, treatment_observation, control_baseline, control_observation)
    with_cluster_variance = evaluate_controlled_group(
        treatment_baseline, treatment_observation, control_baseline, control_observation,
        control_page_deltas=[0.0005, 0.0006, 0.05],  # two flat pages, one wildly different
    )
    assert any("between-page" in n for n in with_cluster_variance.notes) or any("only" in n for n in with_cluster_variance.notes)
    # The cluster-aware z-score must never be more extreme (more "significant
    # looking") than the naive pooled-only estimate once heterogeneity is
    # accounted for honestly.
    assert abs(with_cluster_variance.z_score) <= abs(pooled_only.z_score) + 1e-9


def test_too_few_control_pages_for_cluster_variance_says_so_explicitly():
    result = evaluate_controlled_group(wm(100, 5000), wm(150, 5000), wm(100, 5000), wm(150, 5000), control_page_deltas=[0.01])
    assert len([1]) == 1  # sanity
    assert MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE == 2
    assert any("cannot estimate between-page variance" in n for n in result.notes)


# =========================================================== non-causal labelling
def test_single_page_result_never_claims_causal_proof():
    from rankseo.experiments.statistics import evaluate_single_page

    result = evaluate_single_page(wm(50, 5000), wm(150, 5000))
    assert "none" in result.causal_claim.lower()
    assert any("ranking" in n or "seasonal" in n for n in result.notes)


def test_controlled_group_result_is_suggestive_not_proof():
    result = evaluate_controlled_group(wm(50, 5000), wm(150, 5000), wm(50, 5000), wm(60, 5000))
    assert "suggestive" in result.causal_claim.lower()
    assert "not" in result.causal_claim.lower()


# =========================================================== sequential testing cap
def test_repeated_insufficient_evidence_eventually_concludes_inconclusive_instead_of_testing_forever(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
    session.commit()

    # Never seed any search data at all: every window stays below
    # MIN_IMPRESSIONS_PER_WINDOW forever, so every evaluation is
    # insufficient_evidence and the window keeps extending... until the cap.
    today = date(2026, 6, 1)
    decisions = []
    for _ in range(MAX_WINDOW_EXTENSIONS + 2):
        evaluation = run_evaluation(session, experiment=experiment, today=today)
        session.commit()
        decisions.append(evaluation.decision)
        today = experiment.observation_end + timedelta(days=1)

    assert all(d == DECISION_INSUFFICIENT_EVIDENCE for d in decisions)
    # The experiment must have stopped extending and been handed to a
    # human well before an unbounded number of attempts.
    final_evaluation = decisions[-1]
    assert final_evaluation == DECISION_INSUFFICIENT_EVIDENCE
    session.refresh(experiment)
    assert experiment.status == EXPERIMENT_STATUS_EVALUATED

    from rankseo.models import ExperimentEvaluation

    last_row = session.execute(
        select(ExperimentEvaluation).where(ExperimentEvaluation.experiment_id == experiment.id).order_by(ExperimentEvaluation.created_at.desc()).limit(1)
    ).scalar_one()
    assert last_row.proposed_action == "investigate"
    assert "maximum" in last_row.action_note.lower() or "extensions" in last_row.action_note.lower()
    assert "sequential_testing_note" in last_row.evidence
