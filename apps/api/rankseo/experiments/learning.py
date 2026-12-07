"""The per-site continuous-learning knowledge base.

Deterministic tallies only — no model training, no cross-tenant transfer
(every record is keyed by ``site_id`` and this module never reads another
site's rows), and a dimension with no history yet gets the neutral default
(``preference_score=0.0``, ``confidence="insufficient_evidence"``) rather
than a biased guess.

``preference_score`` is informational in this batch: it is computed,
persisted, and surfaced on the Learning Intelligence dashboard, but the
Phase 4 generator does not yet consult it (deliberately — see
docs/LEARNING_ENGINE.md for why that wiring is left to a later batch rather
than risking a regression to Phase 4's already-tested strategy-priority
logic under time pressure).
"""

from __future__ import annotations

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
    """Read-through accessor for a future caller (e.g. a later batch's
    generator wiring). Returns the neutral default when there is no
    history yet — never biases toward or against an unseen strategy."""
    row = session.execute(
        select(LearningRecord).where(
            LearningRecord.site_id == site_id, LearningRecord.dimension_type == dimension_type,
            LearningRecord.dimension_key == dimension_key,
        )
    ).scalar_one_or_none()
    if row is None:
        return 0.0, "insufficient_evidence"
    return row.preference_score, row.confidence
