"""Tests for the Phase 6 experimentation and continuous learning engine:
the statistics module's 8 named deterministic scenarios, contamination
detection, the full experiment lifecycle, the learning knowledge base, the
adaptive action engine (including the churn guard), and the API/tenancy
surface.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from rankseo.experiments import learning
from rankseo.experiments.actions import apply_action, automation_is_authorised, decide_action
from rankseo.experiments.contamination import detect_contamination
from rankseo.experiments.engine import run_evaluation
from rankseo.experiments.experiments import ExperimentCreationError, create_experiment
from rankseo.experiments.metrics import WindowMetrics
from rankseo.experiments.statistics import evaluate_controlled_group, evaluate_single_page
from rankseo.models import (
    CANDIDATE_SELECTED,
    DATA_SOURCE_GSC_API,
    DECISION_CONTINUE_MONITORING,
    DECISION_DECLINED,
    DECISION_EXPERIMENT_COMPROMISED,
    DECISION_IMPROVED,
    DECISION_INSUFFICIENT_EVIDENCE,
    DECISION_NO_MEANINGFUL_DIFFERENCE,
    EXPERIMENT_STATUS_COMPROMISED,
    EXPERIMENT_STATUS_EVALUATED,
    EXPERIMENT_STATUS_MEASURING,
    MODE_CONTROLLED_GROUP,
    MODE_SINGLE_PAGE_OBSERVATIONAL,
    POLICY_AUTOMATED,
    RECOMMENDATION_PUBLISHED,
    RECOMMENDATION_RETAINED,
    VERSION_PUBLISHED,
    VERSION_ROLLED_BACK,
    ConnectorInstallation,
    LearningRecord,
    MetadataCandidate,
    MetadataVersion,
    OptimisationRecommendation,
    Page,
    SearchPageDaily,
    Site,
    Workspace,
)
from rankseo.publish.policy import default_policy_for
from rankseo.publish.signing import issue_keypair
from rankseo.security import stable_hash

from .conftest import make_member, register_site

EXP_ORIGIN = "https://exp-fixture.rankseo.test"


# --------------------------------------------------------------- DB helpers
def _seed_site(session) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Experiment fixture", slug=f"experiment-fixture-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Experiment fixture site", origin=EXP_ORIGIN,
        url_prefix=f"{EXP_ORIGIN}/", property_key=f"{EXP_ORIGIN}/", is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    return site


def _seed_page(session, site: Site, path: str) -> Page:
    page = Page(workspace_id=site.workspace_id, site_id=site.id, url=f"{EXP_ORIGIN}{path}", url_path=path, title="Old", meta_description="Old.")
    session.add(page)
    session.flush()
    return page


def _seed_metrics(session, site: Site, page: Page, *, on_date: date, clicks: int, impressions: int, avg_position: float) -> None:
    session.add(
        SearchPageDaily(
            workspace_id=site.workspace_id, site_id=site.id, date=on_date, page_url=page.url, page_url_hash=stable_hash(page.url),
            page_id=page.id, clicks=clicks, impressions=impressions, sum_top_position=avg_position * impressions,
            source=DATA_SOURCE_GSC_API, is_final=True,
        )
    )
    session.flush()


def _seed_version(session, site: Site, page: Page, *, deployed_at: datetime, title: str = "New title", description: str = "New description.", version_number: int = 1) -> MetadataVersion:
    candidate = MetadataCandidate(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, strategy="primary_keyword_alignment",
        title=title, description=description, score=90.0, confidence="high", hard_failures=[], warnings=[],
        status=CANDIDATE_SELECTED, content_fingerprint=f"fp-{page.id}-{version_number}",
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
        recommendation_id=recommendation.id, candidate_id=candidate.id, version_number=version_number,
        published_title=title, published_description=description, state=VERSION_PUBLISHED, deployed_at=deployed_at,
    )
    session.add(version)
    session.flush()
    return version


def wm(clicks: int, impressions: int, avg_position: float, *, start: date | None = None, end: date | None = None) -> WindowMetrics:
    d = start or date(2026, 1, 1)
    return WindowMetrics(start=d, end=end or d, clicks=clicks, impressions=impressions, sum_position=avg_position * impressions)


# =========================================================== statistics: 8 named scenarios
class TestEightScenarios:
    def test_1_genuine_improvement(self):
        result = evaluate_single_page(wm(50, 5000, 8.0), wm(150, 5000, 8.0))
        assert result.decision == DECISION_IMPROVED
        assert result.effect_size > 0

    def test_2_decline(self):
        result = evaluate_single_page(wm(150, 5000, 8.0), wm(50, 5000, 8.0))
        assert result.decision == DECISION_DECLINED
        assert result.effect_size < 0

    def test_3_no_effect(self):
        result = evaluate_single_page(wm(100, 5000, 8.0), wm(103, 5000, 8.0))
        assert result.decision == DECISION_NO_MEANINGFUL_DIFFERENCE

    def test_4_low_sample_is_insufficient_evidence(self):
        result = evaluate_single_page(wm(2, 20, 8.0), wm(5, 20, 8.0))
        assert result.decision == DECISION_INSUFFICIENT_EVIDENCE

    def test_5_seasonal_interference_is_correctly_netted_out_by_mode_a(self):
        """Mode B (observational) sees the same site-wide seasonal lift the
        control group also sees, and mistakes it for a real effect. Mode A
        (controlled group) nets it out and correctly finds no differential
        effect — this is the entire reason the controlled mode exists."""
        treatment_baseline, treatment_observation = wm(50, 5000, 8.0), wm(150, 5000, 8.0)
        control_baseline, control_observation = wm(50, 5000, 8.0), wm(150, 5000, 8.0)
        mode_b = evaluate_single_page(treatment_baseline, treatment_observation)
        mode_a = evaluate_controlled_group(treatment_baseline, treatment_observation, control_baseline, control_observation)
        assert mode_b.decision == DECISION_IMPROVED
        assert mode_a.decision == DECISION_NO_MEANINGFUL_DIFFERENCE

    def test_6_ranking_position_change_is_flagged_by_contamination_not_statistics(self, session):
        """The statistics module alone cannot distinguish a CTR change
        caused by the metadata wording from one caused by a ranking shift —
        that is contamination.py's job, exercised end-to-end via the engine
        in test_position_shift_contamination below. Here we only confirm
        the raw statistical result still computes normally; the override
        happens one layer up."""
        result = evaluate_single_page(wm(50, 5000, 15.0), wm(150, 5000, 5.0))
        assert result.decision == DECISION_IMPROVED  # numbers alone say "improved"; engine.py overrides this

    def test_7_zero_impressions_is_insufficient_evidence(self):
        result = evaluate_single_page(wm(0, 0, 0.0), wm(0, 0, 0.0))
        assert result.decision == DECISION_INSUFFICIENT_EVIDENCE

    def test_8_control_group_contamination_is_detected(self, session):
        site = _seed_site(session)
        treatment = _seed_page(session, site, "/treatment")
        control = _seed_page(session, site, "/control")
        version = _seed_version(session, site, treatment, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        experiment = create_experiment(session, site=site, page=treatment, metadata_version=version, experiment_type="title", mode=MODE_CONTROLLED_GROUP, control_page_ids=[control.id])
        session.commit()
        # The control page itself receives a change during the observation window.
        # version_number is a site-wide monotonic counter (now a database
        # unique constraint, not just an index), so the control page's own
        # version must not reuse the treatment page's version_number=1.
        _seed_version(session, site, control, deployed_at=datetime(2026, 1, 5, tzinfo=timezone.utc), version_number=2)
        session.commit()

        flags = detect_contamination(session, experiment=experiment, treatment_baseline=wm(50, 5000, 8.0), treatment_observation=wm(60, 5000, 8.0))
        assert any("control_group_contaminated" in f for f in flags)


def test_position_shift_contamination_overrides_the_statistical_decision(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    deployed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    version = _seed_version(session, site, page, deployed_at=deployed_at)
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", mode=MODE_SINGLE_PAGE_OBSERVATIONAL, observation_days=28)
    session.commit()

    _seed_metrics(session, site, page, on_date=experiment.baseline_start, clicks=50, impressions=5000, avg_position=15.0)
    _seed_metrics(session, site, page, on_date=experiment.observation_start, clicks=150, impressions=5000, avg_position=5.0)
    session.commit()

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1))
    assert evaluation.decision == DECISION_EXPERIMENT_COMPROMISED
    assert any("position_shift" in f for f in evaluation.contamination_flags)


# =========================================================== engine lifecycle
def test_window_not_complete_yields_continue_monitoring_and_does_not_touch_status(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title")
    session.commit()

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 1, 10))  # well inside the 28-day window
    assert evaluation.decision == DECISION_CONTINUE_MONITORING
    assert experiment.status == EXPERIMENT_STATUS_MEASURING


def test_insufficient_evidence_extends_the_observation_window(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
    session.commit()
    original_end = experiment.observation_end

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1))  # window complete, but no data at all
    assert evaluation.decision == DECISION_INSUFFICIENT_EVIDENCE
    assert experiment.status == EXPERIMENT_STATUS_MEASURING
    assert experiment.observation_end == original_end + timedelta(days=28)


def test_full_lifecycle_improved_retains_and_feeds_learning(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
    session.commit()
    _seed_metrics(session, site, page, on_date=experiment.baseline_start, clicks=50, impressions=5000, avg_position=8.0)
    _seed_metrics(session, site, page, on_date=experiment.observation_start, clicks=150, impressions=5000, avg_position=8.0)
    session.commit()

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1), auto_apply=True)
    session.commit()

    assert evaluation.decision == DECISION_IMPROVED
    assert evaluation.proposed_action == "retain"
    assert evaluation.action_status == "applied"
    recommendation = session.get(OptimisationRecommendation, experiment.recommendation_id)
    assert recommendation.status == RECOMMENDATION_RETAINED

    record = session.execute(select(LearningRecord).where(LearningRecord.site_id == site.id, LearningRecord.dimension_key == "primary_keyword_alignment")).scalar_one()
    assert record.improved_count == 1
    assert record.preference_score == 1.0
    assert record.confidence == "low"  # only one sample so far


def test_declined_restores_via_rollback_when_auto_apply_authorised(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
    keypair = issue_keypair()
    installation = ConnectorInstallation(
        workspace_id=site.workspace_id, site_id=site.id, signing_public_key=keypair.public_key_b64,
        signing_private_key_encrypted=keypair.private_key_encrypted, status="connected", publishing_enabled=True,
    )
    session.add(installation)
    policy = default_policy_for(site.id, site.workspace_id)
    policy.mode = POLICY_AUTOMATED
    session.add(policy)
    session.commit()

    _seed_metrics(session, site, page, on_date=experiment.baseline_start, clicks=150, impressions=5000, avg_position=8.0)
    _seed_metrics(session, site, page, on_date=experiment.observation_start, clicks=50, impressions=5000, avg_position=8.0)
    session.commit()

    assert automation_is_authorised(session, site_id=site.id) is True
    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1))
    session.commit()

    assert evaluation.decision == DECISION_DECLINED
    assert evaluation.proposed_action == "restore"
    assert evaluation.action_status == "applied"
    version_row = session.get(MetadataVersion, version.id)
    assert version_row.state == VERSION_ROLLED_BACK


def test_declined_without_automation_leaves_action_pending(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
    session.add(default_policy_for(site.id, site.workspace_id))  # monitor_only default
    session.commit()
    _seed_metrics(session, site, page, on_date=experiment.baseline_start, clicks=150, impressions=5000, avg_position=8.0)
    _seed_metrics(session, site, page, on_date=experiment.observation_start, clicks=50, impressions=5000, avg_position=8.0)
    session.commit()

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1))
    session.commit()

    assert evaluation.action_status == "pending"
    assert experiment.status == EXPERIMENT_STATUS_EVALUATED  # decided, but action not yet taken
    version_row = session.get(MetadataVersion, version.id)
    assert version_row.state == VERSION_PUBLISHED  # nothing touched without authorisation


def test_compromised_experiment_never_feeds_learning_as_a_clean_outcome(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
    session.commit()
    _seed_metrics(session, site, page, on_date=experiment.baseline_start, clicks=50, impressions=5000, avg_position=15.0)
    _seed_metrics(session, site, page, on_date=experiment.observation_start, clicks=150, impressions=5000, avg_position=5.0)
    session.commit()

    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 6, 1))
    session.commit()

    assert evaluation.decision == DECISION_EXPERIMENT_COMPROMISED
    assert experiment.status == EXPERIMENT_STATUS_COMPROMISED
    record = session.execute(select(LearningRecord).where(LearningRecord.site_id == site.id, LearningRecord.dimension_key == "primary_keyword_alignment")).scalar_one()
    assert record.compromised_count == 1
    assert record.improved_count == 0 and record.declined_count == 0  # a compromised run is tallied but never scored as evidence either way


def test_creating_a_controlled_group_experiment_rejects_the_treatment_page_as_its_own_control(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ExperimentCreationError):
        create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", mode=MODE_CONTROLLED_GROUP, control_page_ids=[page.id])


def test_creating_an_experiment_for_an_undeployed_version_is_refused(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    candidate = MetadataCandidate(workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, strategy="x", title="t", description="d", content_fingerprint="f")
    session.add(candidate)
    session.flush()
    version = MetadataVersion(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, page_url=page.url, page_url_hash=stable_hash(page.url),
        candidate_id=candidate.id, version_number=1, published_title="t", published_description="d", state="pending",
    )
    session.add(version)
    session.commit()
    with pytest.raises(ExperimentCreationError):
        create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title")


# =========================================================== learning engine
def test_learning_record_defaults_are_neutral_when_sparse(session):
    site = _seed_site(session)
    score, confidence = learning.get_preference(session, site_id=site.id, dimension_type="strategy", dimension_key="never_seen_strategy")
    assert score == 0.0
    assert confidence == "insufficient_evidence"


def test_learning_is_scoped_per_site_never_cross_tenant(session):
    site_a = _seed_site(session)
    site_b = _seed_site(session)
    learning.record_outcome(session, workspace_id=site_a.workspace_id, site_id=site_a.id, strategy="geographic_relevance", page_category=None, decision=DECISION_IMPROVED)
    session.commit()
    score_a, _ = learning.get_preference(session, site_id=site_a.id, dimension_type="strategy", dimension_key="geographic_relevance")
    score_b, confidence_b = learning.get_preference(session, site_id=site_b.id, dimension_type="strategy", dimension_key="geographic_relevance")
    assert score_a == 1.0
    assert score_b == 0.0 and confidence_b == "insufficient_evidence"  # site B's record is untouched


# =========================================================== adaptive actions / churn guard
def test_decide_action_maps_every_decision_to_a_sensible_action():
    assert decide_action(DECISION_IMPROVED, consecutive_non_improved_count=0)[0] == "retain"
    assert decide_action(DECISION_DECLINED, consecutive_non_improved_count=0)[0] == "restore"
    assert decide_action(DECISION_NO_MEANINGFUL_DIFFERENCE, consecutive_non_improved_count=0)[0] == "retain"
    assert decide_action(DECISION_INSUFFICIENT_EVIDENCE, consecutive_non_improved_count=0)[0] == "extend"
    assert decide_action(DECISION_CONTINUE_MONITORING, consecutive_non_improved_count=0)[0] == "extend"
    assert decide_action(DECISION_EXPERIMENT_COMPROMISED, consecutive_non_improved_count=0)[0] == "investigate"


def test_churn_guard_forces_pause_after_the_limit_instead_of_restoring_again():
    action, reason = decide_action(DECISION_DECLINED, consecutive_non_improved_count=3)
    assert action == "pause"
    assert "consecutive" in reason


def test_apply_action_without_auto_apply_never_executes_anything(session):
    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title")
    session.commit()
    evaluation = run_evaluation(session, experiment=experiment, today=date(2026, 1, 5))  # continue_monitoring, harmless
    outcome = apply_action(session, experiment=experiment, evaluation=evaluation, auto_apply=False)
    assert outcome.applied is False


# =========================================================== API / tenancy
@pytest.fixture()
def exp_site(owner):
    response = owner.post("/api/v1/workspaces", json={"name": "Experiments API fixture", "kind": "demo"})
    assert response.status_code == 201
    workspace_id = response.json()["id"]
    site = register_site(owner, workspace_id, name="Experiments API site", url_prefix="https://exp-api.rankseo.test/")
    return workspace_id, site["id"]


def test_create_experiment_via_api_and_evaluate_it(owner, exp_site, session):
    workspace_id, site_id = exp_site
    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    session.commit()

    response = owner.post(
        f"/api/v1/sites/{site_id}/experiments",
        json={"page_id": page.id, "metadata_version_id": version.id, "experiment_type": "title"},
    )
    assert response.status_code == 201, response.text
    experiment_id = response.json()["id"]
    assert response.json()["status"] == EXPERIMENT_STATUS_MEASURING

    from rankseo.models import Experiment

    experiment_row = session.get(Experiment, experiment_id)
    _seed_metrics(session, site, page, on_date=experiment_row.baseline_start, clicks=50, impressions=5000, avg_position=8.0)
    _seed_metrics(session, site, page, on_date=experiment_row.observation_start, clicks=150, impressions=5000, avg_position=8.0)
    session.commit()

    evaluate_response = owner.post(f"/api/v1/sites/{site_id}/experiments/{experiment_id}/evaluate", json={})
    assert evaluate_response.status_code == 200, evaluate_response.text
    body = evaluate_response.json()
    # The real current date is well past the 2026-01-28 observation window
    # (the API route never accepts a "today" override), so this resolves
    # to a real decision rather than continue_monitoring.
    assert body["decision"] == DECISION_IMPROVED
    assert body["action_status"] == "pending"  # no connector/automation configured for this site

    listing = owner.get(f"/api/v1/sites/{site_id}/experiments")
    assert listing.status_code == 200
    assert listing.json()["meta"]["total"] == 1

    learning_response = owner.get(f"/api/v1/sites/{site_id}/learning")
    assert learning_response.status_code == 200


def test_create_experiment_rejects_a_control_page_from_another_site(owner, exp_site, workspace_a, session):
    workspace_id, site_id = exp_site
    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    session.commit()
    other_site_row = register_site(owner, workspace_a, name="Other site", url_prefix="https://other-tenant-exp.test/")
    other_site = session.execute(select(Site).where(Site.id == other_site_row["id"])).scalar_one()
    other_page = _seed_page(session, other_site, "/elsewhere")
    session.commit()

    response = owner.post(
        f"/api/v1/sites/{site_id}/experiments",
        json={"page_id": page.id, "metadata_version_id": version.id, "experiment_type": "title", "mode": "controlled_group", "control_page_ids": [other_page.id]},
    )
    assert response.status_code == 422


def test_viewer_cannot_create_or_evaluate_experiments(owner, exp_site, session):
    workspace_id, site_id = exp_site
    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    session.commit()
    viewer = make_member(owner, workspace_id, "exp-viewer@example.test", "viewer", "ExpViewer!2026x")

    response = viewer.post(f"/api/v1/sites/{site_id}/experiments", json={"page_id": page.id, "metadata_version_id": version.id, "experiment_type": "title"})
    assert response.status_code == 403


def test_cross_tenant_experiment_access_404s(owner, workspace_a, session):
    response = owner.post("/api/v1/workspaces", json={"name": "Tenant B Experiments", "kind": "live"})
    user_b_workspace = response.json()["id"]
    site_a = register_site(owner, workspace_a, name="Tenant A exp", url_prefix="https://tenant-a-exp.test/")

    response = owner.get(f"/api/v1/sites/{site_a['id']}/experiments")
    assert response.status_code == 200  # sanity: owner can see their own site's (empty) list

    user_b = make_member(owner, user_b_workspace, "exp-b@example.test", "viewer", "ExpBPass!2026x")
    user_b.login()
    response = user_b.get(f"/api/v1/sites/{site_a['id']}/experiments")
    assert response.status_code == 404


# =========================================================== scheduling hardening
def test_sweep_experiments_cli_is_idempotent_within_the_same_day(session):
    """Batch 2.1 hardening: an overlapping or re-fired cron invocation
    (a slow previous run still finishing, an operator running the command
    twice by hand) must queue at most one experiment_sweep job per site
    per day, not one per invocation."""
    import argparse

    from rankseo.cli import cmd_sweep_experiments
    from rankseo.jobs import JOB_QUEUED, JOB_RUNNING
    from rankseo.models import JobRun

    site = _seed_site(session)
    page = _seed_page(session, site, "/rooms")
    version = _seed_version(session, site, page, deployed_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title")
    session.commit()

    args = argparse.Namespace(max_jobs=0, no_drain=True)
    cmd_sweep_experiments(args)
    cmd_sweep_experiments(args)  # a second, immediate invocation

    jobs = list(
        session.execute(select(JobRun).where(JobRun.site_id == site.id, JobRun.status.in_([JOB_QUEUED, JOB_RUNNING]))).scalars()
    )
    assert len(jobs) == 1, f"expected exactly one queued experiment_sweep job, found {len(jobs)}"


def test_bulk_metadata_generation_job_also_has_an_idempotency_key(session):
    """The same hardening applied to the Phase 4 bulk-generation job
    (fixed via the API layer; this confirms the job-queue-level guarantee
    it now relies on)."""
    from rankseo.jobs import DuplicateJobError, enqueue
    from rankseo.tasks import JOB_METADATA_GENERATION

    site = _seed_site(session)
    session.commit()
    enqueue(session, kind=JOB_METADATA_GENERATION, workspace_id=site.workspace_id, site_id=site.id, payload={}, idempotency_key=f"metadata_generation:{site.id}")
    session.commit()
    try:
        enqueue(session, kind=JOB_METADATA_GENERATION, workspace_id=site.workspace_id, site_id=site.id, payload={}, idempotency_key=f"metadata_generation:{site.id}")
        raise AssertionError("expected DuplicateJobError")
    except DuplicateJobError:
        pass
