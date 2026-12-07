"""The per-site continuous-learning knowledge base.

Deterministic tallies only — no model training, no cross-tenant transfer
(every record is keyed by ``site_id`` and this module never reads another
site's rows), and a dimension with no history yet gets the neutral default
(``preference_score=0.0``, ``confidence="insufficient_evidence"``) rather
than a biased guess.

``preference_score`` now feeds the Phase 4 generator's candidate ranking
(see ``optimisation/recommendations.py::generate_for_page`` and
``strategy_ranking_adjustment`` below) through a small, fixed-magnitude,
confidence-gated nudge applied only *after* hard validation has already
run — it can tie-break between already-valid candidates, never resurrect
one that failed business rules or factual checks. See
docs/LEARNING_ENGINE.md for the full design and
``docs/BATCH_2_1_HARDENING.md`` for why this wiring, originally deferred in
Batch 2, was completed in Batch 2.1.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    DECISION_DECLINED,
    DECISION_EXPERIMENT_COMPROMISED,
    DECISION_IMPROVED,
    DECISION_NO_MEANINGFUL_DIFFERENCE,
    LEARNING_DIMENSION_PAGE_CATEGORY,
    LEARNING_DIMENSION_STRATEGY,
    LearningRecord,
)

MIN_SAMPLES_FOR_MEDIUM_CONFIDENCE = 3
MIN_SAMPLES_FOR_HIGH_CONFIDENCE = 10


def _confidence_for_sample(total: int) -> str:
    if total == 0:
        return "insufficient_evidence"
    if total >= MIN_SAMPLES_FOR_HIGH_CONFIDENCE:
        return "high"
    if total >= MIN_SAMPLES_FOR_MEDIUM_CONFIDENCE:
        return "medium"
    return "low"


def _get_or_create(session: Session, *, workspace_id: str, site_id: str, dimension_type: str, dimension_key: str) -> LearningRecord:
    row = session.execute(
        select(LearningRecord).where(
            LearningRecord.site_id == site_id, LearningRecord.dimension_type == dimension_type,
            LearningRecord.dimension_key == dimension_key,
        )
    ).scalar_one_or_none()
    if row is None:
        row = LearningRecord(workspace_id=workspace_id, site_id=site_id, dimension_type=dimension_type, dimension_key=dimension_key)
        session.add(row)
        session.flush()
    return row


def _apply_decision(row: LearningRecord, decision: str) -> None:
    if decision == DECISION_IMPROVED:
        row.improved_count += 1
    elif decision == DECISION_DECLINED:
        row.declined_count += 1
    elif decision == DECISION_NO_MEANINGFUL_DIFFERENCE:
        row.no_effect_count += 1
    elif decision == DECISION_EXPERIMENT_COMPROMISED:
        row.compromised_count += 1
    total = row.improved_count + row.declined_count + row.no_effect_count
    # Compromised runs taught us nothing usable about the strategy itself,
    # so they count toward "how often does this stay clean" implicitly (via
    # their own column) but never move the preference score either way.
    row.preference_score = ((row.improved_count - row.declined_count) / total) if total > 0 else 0.0
    row.confidence = _confidence_for_sample(total)


def record_outcome(
    session: Session, *, workspace_id: str, site_id: str, strategy: str | None, page_category: str | None, decision: str,
) -> list[LearningRecord]:
    """Fold one experiment's terminal decision into this site's own
    knowledge base, by strategy and by page category independently.
    Callers only ever pass a learning-eligible decision (see
    ``models.LEARNING_ELIGIBLE_DECISIONS``) — this function does not
    re-check that, so it is enforced once, at the call site in
    ``engine.py``."""
    updated: list[LearningRecord] = []
    if strategy:
        row = _get_or_create(session, workspace_id=workspace_id, site_id=site_id, dimension_type=LEARNING_DIMENSION_STRATEGY, dimension_key=strategy)
        _apply_decision(row, decision)
        updated.append(row)
    if page_category:
        row = _get_or_create(session, workspace_id=workspace_id, site_id=site_id, dimension_type=LEARNING_DIMENSION_PAGE_CATEGORY, dimension_key=page_category)
        _apply_decision(row, decision)
        updated.append(row)
    session.flush()
    return updated


def get_preference(session: Session, *, site_id: str, dimension_type: str, dimension_key: str) -> tuple[float, str]:
    """Read-through accessor. Returns the neutral default
    (``0.0, "insufficient_evidence"``) when there is no history yet for
    this exact site and dimension — never biases toward or against a
    strategy this site has not tried, and never reads another tenant's
    rows (every query here is filtered by ``site_id``)."""
    row = session.execute(
        select(LearningRecord).where(
            LearningRecord.site_id == site_id, LearningRecord.dimension_type == dimension_type,
            LearningRecord.dimension_key == dimension_key,
        )
    ).scalar_one_or_none()
    if row is None:
        return 0.0, "insufficient_evidence"
    return row.preference_score, row.confidence


#: The confidence levels (see ``_confidence_for_sample``) at which a
#: preference is backed by enough samples to influence a ranking decision
#: at all. "low" (1-2 samples) is deliberately excluded — a single
#: experiment outcome is noise, not evidence, and must not move anything.
CONFIDENCE_LEVELS_SUFFICIENT_FOR_RANKING = frozenset({"medium", "high"})

#: The most a learned preference may ever move a candidate's effective
#: ranking score, on the same 0-100 scale as the quality score itself. Kept
#: small and fixed (not configurable per site) specifically so historical
#: results can tie-break between closely-matched candidates but can never
#: "dominate candidate selection" — a candidate that scores materially
#: higher on business relevance, intent, keyword relevance, readability,
#: factual accuracy, uniqueness and display suitability combined always
#: wins regardless of what this site's history says about its strategy.
MAX_RANKING_ADJUSTMENT = 5.0


@dataclass(slots=True)
class LearningAdjustment:
    """One strategy's bounded nudge for one ranking decision, kept
    alongside the candidate it applied to for full explainability — stored
    verbatim in ``MetadataCandidate.score_components["learning"]`` by the
    caller, never silently applied and discarded."""

    strategy: str
    preference_score: float
    confidence: str
    sample_size: int
    adjustment: float
    applied: bool
    reason: str


def strategy_ranking_adjustment(session: Session, *, site_id: str, strategy: str) -> LearningAdjustment:
    """The bounded ranking nudge for one generation strategy on one site,
    used only to help choose between already-hard-validated, already
    quality-scored candidates (see
    ``optimisation/recommendations.py::generate_for_page``) — this function
    has no way to affect, and is never called before, hard validation or
    the quality score itself."""
    row = session.execute(
        select(LearningRecord).where(
            LearningRecord.site_id == site_id, LearningRecord.dimension_type == LEARNING_DIMENSION_STRATEGY,
            LearningRecord.dimension_key == strategy,
        )
    ).scalar_one_or_none()
    if row is None:
        return LearningAdjustment(
            strategy=strategy, preference_score=0.0, confidence="insufficient_evidence", sample_size=0,
            adjustment=0.0, applied=False, reason="No experiment history yet for this strategy on this site.",
        )
    sample_size = row.improved_count + row.declined_count + row.no_effect_count
    if row.confidence not in CONFIDENCE_LEVELS_SUFFICIENT_FOR_RANKING:
        return LearningAdjustment(
            strategy=strategy, preference_score=row.preference_score, confidence=row.confidence,
            sample_size=sample_size, adjustment=0.0, applied=False,
            reason=f"Only {sample_size} sample(s) so far ('{row.confidence}' confidence) — too little to influence ranking yet.",
        )
    adjustment = row.preference_score * MAX_RANKING_ADJUSTMENT
    direction = "helped" if adjustment > 0 else "hurt" if adjustment < 0 else "had no net effect for"
    return LearningAdjustment(
        strategy=strategy, preference_score=row.preference_score, confidence=row.confidence, sample_size=sample_size,
        adjustment=adjustment, applied=True,
        reason=(
            f"This site's own experiment history ({row.improved_count} improved / {row.declined_count} declined / "
            f"{row.no_effect_count} no-effect, {sample_size} sample(s)) shows this strategy has {direction} past "
            f"changes on this site, worth {adjustment:+.1f} ranking point(s), bounded to ±{MAX_RANKING_ADJUSTMENT:.0f}."
        ),
    )
