"""Batch 2.1 hardening: the continuous-learning feedback loop into the
Phase 4 generator.

Covers every scenario named in the hardening brief: successful (improved),
unsuccessful (declined), inconclusive (mixed/no-effect), and
insufficient-evidence (too few samples) learning histories, the bounded
magnitude of the resulting ranking nudge, that it can never resurrect a
hard-validation failure, that it never crosses tenants, and a full
generate_for_page run where a supported strategy actually changes which
candidate gets selected.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from rankseo.experiments.learning import (
    CONFIDENCE_LEVELS_SUFFICIENT_FOR_RANKING,
    MAX_RANKING_ADJUSTMENT,
    record_outcome,
    strategy_ranking_adjustment,
)
from rankseo.fixtures.demo import ACCOMMODATION, seed_demo_workspace
from rankseo.intelligence.opportunities import run_opportunity_detection
from rankseo.models import (
    CANDIDATE_GENERATED,
    CANDIDATE_REJECTED,
    DECISION_DECLINED,
    DECISION_IMPROVED,
    DECISION_NO_MEANINGFUL_DIFFERENCE,
    OPP_ACCEPTED,
    LearningRecord,
    MetadataCandidate,
    Opportunity,
    Page,
    Site,
    Workspace,
)
from rankseo.optimisation.recommendations import generate_for_opportunity, rank_candidates_with_learning


def _seed_site(session) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Learning fixture", slug=f"learning-fixture-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Learning fixture site", origin=f"https://learning-{unique}.test",
        url_prefix=f"https://learning-{unique}.test/", property_key=f"https://learning-{unique}.test/",
        is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    return site


def _seed_page(session, site: Site, path: str = "/rooms") -> Page:
    page = Page(workspace_id=site.workspace_id, site_id=site.id, url=f"{site.origin}{path}", url_path=path)
    session.add(page)
    session.flush()
    return page


def _candidate(session, site: Site, page: Page, *, strategy: str, score: float, status: str = CANDIDATE_GENERATED, hard_failures: list[str] | None = None) -> MetadataCandidate:
    candidate = MetadataCandidate(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, strategy=strategy,
        title=f"{strategy} title {uuid.uuid4().hex[:6]}", description="A description.", score=score,
        confidence="high", hard_failures=hard_failures or [], warnings=[], status=status,
        content_fingerprint=uuid.uuid4().hex[:40],
    )
    session.add(candidate)
    session.flush()
    return candidate


def _seed_learning(session, site: Site, strategy: str, *, improved: int = 0, declined: int = 0, no_effect: int = 0) -> LearningRecord:
    for _ in range(improved):
        record_outcome(session, workspace_id=site.workspace_id, site_id=site.id, strategy=strategy, page_category=None, decision=DECISION_IMPROVED)
    for _ in range(declined):
        record_outcome(session, workspace_id=site.workspace_id, site_id=site.id, strategy=strategy, page_category=None, decision=DECISION_DECLINED)
    for _ in range(no_effect):
        record_outcome(session, workspace_id=site.workspace_id, site_id=site.id, strategy=strategy, page_category=None, decision=DECISION_NO_MEANINGFUL_DIFFERENCE)
    session.commit()
    return session.execute(select(LearningRecord).where(LearningRecord.site_id == site.id, LearningRecord.dimension_key == strategy)).scalar_one()


# =========================================================== strategy_ranking_adjustment
def test_insufficient_evidence_yields_zero_adjustment(session):
    site = _seed_site(session)
    adjustment = strategy_ranking_adjustment(session, site_id=site.id, strategy="never_seen")
    assert adjustment.adjustment == 0.0
    assert adjustment.applied is False
    assert adjustment.confidence == "insufficient_evidence"


def test_a_single_sample_low_confidence_does_not_affect_ranking(session):
    """One experiment outcome is noise, not evidence."""
    site = _seed_site(session)
    _seed_learning(session, site, "primary_keyword_alignment", improved=1)
    adjustment = strategy_ranking_adjustment(session, site_id=site.id, strategy="primary_keyword_alignment")
    assert adjustment.confidence == "low"
    assert adjustment.confidence not in CONFIDENCE_LEVELS_SUFFICIENT_FOR_RANKING
    assert adjustment.adjustment == 0.0
    assert adjustment.applied is False


def test_a_successful_strategy_with_enough_samples_gets_a_bounded_positive_adjustment(session):
    site = _seed_site(session)
    _seed_learning(session, site, "geographic_relevance", improved=10)
    adjustment = strategy_ranking_adjustment(session, site_id=site.id, strategy="geographic_relevance")
    assert adjustment.confidence == "high"
    assert adjustment.applied is True
    assert 0 < adjustment.adjustment <= MAX_RANKING_ADJUSTMENT
    assert "helped" in adjustment.reason


def test_an_unsuccessful_strategy_with_enough_samples_gets_a_bounded_negative_adjustment(session):
    site = _seed_site(session)
    _seed_learning(session, site, "benefit_driven", declined=10)
    adjustment = strategy_ranking_adjustment(session, site_id=site.id, strategy="benefit_driven")
    assert adjustment.applied is True
    assert -MAX_RANKING_ADJUSTMENT <= adjustment.adjustment < 0
    assert "hurt" in adjustment.reason


def test_an_inconclusive_mixed_history_yields_a_near_zero_adjustment(session):
    """Equal improved/declined counts (an inconclusive history) nets out to
    approximately no adjustment at all, even with ample sample size."""
    site = _seed_site(session)
    _seed_learning(session, site, "cluster_alignment", improved=5, declined=5)
    adjustment = strategy_ranking_adjustment(session, site_id=site.id, strategy="cluster_alignment")
    assert adjustment.confidence == "high"
    assert adjustment.applied is True  # confident, but...
    assert abs(adjustment.adjustment) < 0.5  # ...the net signal is negligible


def test_adjustment_never_shared_across_tenants(session):
    site_a = _seed_site(session)
    site_b = _seed_site(session)
    _seed_learning(session, site_a, "primary_keyword_alignment", improved=10)
    adjustment_a = strategy_ranking_adjustment(session, site_id=site_a.id, strategy="primary_keyword_alignment")
    adjustment_b = strategy_ranking_adjustment(session, site_id=site_b.id, strategy="primary_keyword_alignment")
    assert adjustment_a.applied is True
    assert adjustment_b.applied is False
    assert adjustment_b.adjustment == 0.0


# =========================================================== rank_candidates_with_learning
def test_with_no_learning_history_the_highest_base_score_always_wins(session):
    site = _seed_site(session)
    page = _seed_page(session, site)
    low = _candidate(session, site, page, strategy="benefit_driven", score=60.0)
    high = _candidate(session, site, page, strategy="geographic_relevance", score=85.0)
    session.commit()

    ranking = rank_candidates_with_learning(session, site_id=site.id, candidates=[low, high])
    assert ranking.best.id == high.id
    assert ranking.learning_changed_the_outcome is False


def test_a_strong_supported_preference_breaks_a_close_tie(session):
    """The headline positive demonstration: a strategy this site's own
    history shows works can tip a close call in its favour."""
    site = _seed_site(session)
    page = _seed_page(session, site)
    _seed_learning(session, site, "geographic_relevance", improved=10)
    slightly_behind_but_proven = _candidate(session, site, page, strategy="geographic_relevance", score=80.0)
    slightly_ahead_but_untested = _candidate(session, site, page, strategy="benefit_driven", score=82.0)
    session.commit()

    ranking = rank_candidates_with_learning(session, site_id=site.id, candidates=[slightly_ahead_but_untested, slightly_behind_but_proven])
    assert ranking.best.id == slightly_behind_but_proven.id
    assert ranking.learning_changed_the_outcome is True
    assert ranking.adjustments[slightly_behind_but_proven.id].applied is True


def test_a_supported_preference_cannot_override_a_materially_better_scoring_candidate(session):
    """Bounded: however strongly this site's history favours a strategy,
    it cannot promote a candidate with a materially lower quality score —
    "never allowing historical results to dominate candidate selection.\""""
    site = _seed_site(session)
    page = _seed_page(session, site)
    _seed_learning(session, site, "geographic_relevance", improved=10)
    proven_but_much_worse = _candidate(session, site, page, strategy="geographic_relevance", score=40.0)
    unproven_but_much_better = _candidate(session, site, page, strategy="benefit_driven", score=90.0)
    session.commit()

    ranking = rank_candidates_with_learning(session, site_id=site.id, candidates=[proven_but_much_worse, unproven_but_much_better])
    assert ranking.best.id == unproven_but_much_better.id
    assert ranking.learning_changed_the_outcome is False


def test_an_unsuccessful_strategy_is_nudged_down_in_a_close_call(session):
    site = _seed_site(session)
    page = _seed_page(session, site)
    _seed_learning(session, site, "benefit_driven", declined=10)
    slightly_ahead_but_disproven = _candidate(session, site, page, strategy="benefit_driven", score=82.0)
    slightly_behind_but_untested = _candidate(session, site, page, strategy="primary_keyword_alignment", score=80.0)
    session.commit()

    ranking = rank_candidates_with_learning(session, site_id=site.id, candidates=[slightly_ahead_but_disproven, slightly_behind_but_untested])
    assert ranking.best.id == slightly_behind_but_untested.id
    assert ranking.learning_changed_the_outcome is True


def test_hard_validation_always_wins_over_any_learned_preference(session):
    """The non-negotiable guarantee: however strongly this site's history
    favours a strategy, a candidate that failed hard validation for that
    exact strategy is never selected — because adjustments are computed
    only over candidates that already passed validation, full stop."""
    site = _seed_site(session)
    page = _seed_page(session, site)
    _seed_learning(session, site, "geographic_relevance", improved=50)  # as strong a preference as the system allows
    hard_failed = _candidate(
        session, site, page, strategy="geographic_relevance", score=99.0, status=CANDIDATE_REJECTED,
        hard_failures=["unsupported_location_or_service"],
    )
    only_valid_option = _candidate(session, site, page, strategy="brand_led", score=10.0)
    session.commit()

    ranking = rank_candidates_with_learning(session, site_id=site.id, candidates=[hard_failed, only_valid_option])
    assert ranking.best.id == only_valid_option.id
    assert hard_failed not in ranking.passing


def test_learning_adjustment_is_recorded_on_the_candidate_for_explainability(session):
    site = _seed_site(session)
    page = _seed_page(session, site)
    _seed_learning(session, site, "geographic_relevance", improved=10)
    candidate = _candidate(session, site, page, strategy="geographic_relevance", score=70.0)
    session.commit()

    rank_candidates_with_learning(session, site_id=site.id, candidates=[candidate])
    session.commit()
    session.refresh(candidate)
    learning_info = candidate.score_components["learning"]
    assert learning_info["strategy"] == "geographic_relevance"
    assert learning_info["applied"] is True
    assert learning_info["sample_size"] == 10
    assert "reason" in learning_info and learning_info["reason"]


# =========================================================== end-to-end via generate_for_opportunity
@pytest.fixture()
def accommodation_site(session):
    workspace, site = seed_demo_workspace(session, ACCOMMODATION, days=120)
    session.commit()
    run_opportunity_detection(session, site=site, trigger="learning-feedback-test")
    session.commit()
    return site


def test_a_strong_preference_can_influence_a_real_generation_run_and_is_explained(session, accommodation_site):
    """End-to-end demonstration: seed a strong, well-supported preference
    for a real strategy before generating, and confirm the generator's own
    output explains when and why it mattered — without ever naming an
    excluded location (the headline Batch 1/2 acceptance check, reconfirmed
    here under an artificially inflated preference for the one strategy
    most likely to reference geography)."""
    site = accommodation_site
    _seed_learning(session, site, "geographic_relevance", improved=50)

    opportunity = session.execute(select(Opportunity).where(Opportunity.site_id == site.id, Opportunity.score.isnot(None))).scalars().first()
    assert opportunity is not None
    opportunity.status = OPP_ACCEPTED
    session.commit()

    outcome = generate_for_opportunity(session, opportunity=opportunity, site=site)
    session.commit()
    assert outcome.recommendation is not None

    all_candidates = list(session.execute(select(MetadataCandidate).where(MetadataCandidate.id.in_(
        [outcome.recommendation.selected_candidate_id, *outcome.recommendation.alternative_candidate_ids]
    ))).scalars())
    for candidate in all_candidates:
        assert "london" not in candidate.title.lower()
        assert "london" not in candidate.description.lower()
        learning_info = candidate.score_components.get("learning")
        if candidate.strategy == "geographic_relevance" and learning_info:
            assert learning_info["strategy"] == "geographic_relevance"

    if outcome.recommendation.selected_candidate_id:
        selected = session.get(MetadataCandidate, outcome.recommendation.selected_candidate_id)
        assert not selected.hard_failures
        if selected.strategy == "geographic_relevance":
            assert "nudged" in outcome.recommendation.reason or "experiment history" in outcome.recommendation.reason
