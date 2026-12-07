"""Adaptive optimisation decisions: turning a statistical decision into a
next action, and — only when explicitly authorised — actually taking it.

Every action requires a human to apply it by default. Automatic
application reuses Phase 5's exact double opt-in (``PublishingPolicy.mode
== policy_based_automation`` *and* ``ConnectorInstallation.publishing_enabled``)
so "automation" means the same thing everywhere in this codebase, not a
second, looser definition for experiments.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    ACTION_EXTEND,
    ACTION_INVESTIGATE,
    ACTION_PAUSE,
    ACTION_RESTORE,
    ACTION_RETAIN,
    ACTION_STATUS_APPLIED,
    ACTION_STATUS_DISMISSED,
    DECISION_CONTINUE_MONITORING,
    DECISION_DECLINED,
    DECISION_EXPERIMENT_COMPROMISED,
    DECISION_IMPROVED,
    DECISION_INSUFFICIENT_EVIDENCE,
    DECISION_NO_MEANINGFUL_DIFFERENCE,
    POLICY_AUTOMATED,
    RECOMMENDATION_RETAINED,
    ConnectorInstallation,
    Experiment,
    ExperimentEvaluation,
    OptimisationRecommendation,
    PublishingPolicy,
    Site,
    User,
)
from ..optimisation.recommendations import apply_transition
from .scheduling import CHURN_LIMIT

_DECISION_TO_ACTION = {
    DECISION_IMPROVED: ACTION_RETAIN,
    DECISION_DECLINED: ACTION_RESTORE,
    DECISION_NO_MEANINGFUL_DIFFERENCE: ACTION_RETAIN,
    DECISION_INSUFFICIENT_EVIDENCE: ACTION_EXTEND,
    DECISION_CONTINUE_MONITORING: ACTION_EXTEND,
    DECISION_EXPERIMENT_COMPROMISED: ACTION_INVESTIGATE,
}


def decide_action(decision: str, *, consecutive_non_improved_count: int) -> tuple[str, str]:
    """Returns ``(action, reason)``. A page that has strung together
    ``CHURN_LIMIT`` consecutive non-improved terminal outcomes is paused
    rather than regenerated again, however the latest evaluation reads —
    this is the loop/churn guard, not a per-evaluation decision."""
    if consecutive_non_improved_count >= CHURN_LIMIT and decision in (DECISION_DECLINED, DECISION_NO_MEANINGFUL_DIFFERENCE):
        return ACTION_PAUSE, (
            f"{consecutive_non_improved_count} consecutive non-improved outcomes on this page; pausing further "
            f"automatic regeneration until a human reviews it."
        )
    action = _DECISION_TO_ACTION.get(decision, ACTION_INVESTIGATE)
    if decision == DECISION_DECLINED and action == ACTION_RESTORE:
        return action, "The change measured worse than baseline; restoring the previous (or native) metadata."
    if decision == DECISION_IMPROVED:
        return action, "The change measured better than baseline; retaining it."
    if decision == DECISION_NO_MEANINGFUL_DIFFERENCE:
        return action, "No meaningful difference was detected; retaining the change since there is no evidence it caused harm."
    if decision == DECISION_EXPERIMENT_COMPROMISED:
        return action, "The experiment's result cannot be cleanly attributed to the change; flagged for manual review."
    return action, "Observation window is not yet long enough, or the data is still too sparse, to decide."


@dataclass(slots=True)
class ActionOutcome:
    action: str
    applied: bool
    note: str


def automation_is_authorised(session: Session, *, site_id: str) -> bool:
    policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == site_id)).scalar_one_or_none()
    installation = session.execute(select(ConnectorInstallation).where(ConnectorInstallation.site_id == site_id)).scalar_one_or_none()
    return bool(policy and installation and policy.mode == POLICY_AUTOMATED and installation.publishing_enabled)


def apply_action(
    session: Session, *, experiment: Experiment, evaluation: ExperimentEvaluation, actor: User | None = None, auto_apply: bool = False,
) -> ActionOutcome:
    """Executes ``evaluation.proposed_action`` only when ``auto_apply`` is
    true (the caller is responsible for checking
    ``automation_is_authorised`` first — this function does not re-check
    it, so a human clicking "Apply" in the UI is always allowed to apply a
    pending action regardless of the site's automation setting). Otherwise
    records the action as pending and returns without side effects."""
    action = evaluation.proposed_action
    if not auto_apply:
        return ActionOutcome(action=action, applied=False, note="Awaiting manual review.")

    if action == ACTION_RESTORE:
        from ..publish.deployment import DeploymentError, rollback_page

        site = session.get(Site, experiment.site_id)
        installation = session.execute(select(ConnectorInstallation).where(ConnectorInstallation.site_id == experiment.site_id)).scalar_one_or_none()
        if installation is None:
            evaluation.action_status = ACTION_STATUS_DISMISSED
            return ActionOutcome(action=action, applied=False, note="No connector installed; cannot restore automatically.")
        try:
            rollback_page(session, site=site, installation=installation, page_id=experiment.page_id, actor=actor, reason="Automated restore: experiment declined.")
        except DeploymentError as exc:
            evaluation.action_status = ACTION_STATUS_DISMISSED
            return ActionOutcome(action=action, applied=False, note=str(exc))
    elif action == ACTION_RETAIN and experiment.recommendation_id:
        recommendation = session.get(OptimisationRecommendation, experiment.recommendation_id)
        if recommendation and recommendation.status in ("published", "measuring"):
            apply_transition(session, recommendation, RECOMMENDATION_RETAINED, actor=actor, note="Automated: experiment result supports retaining this change.")
    # ACTION_EXTEND, ACTION_INVESTIGATE, ACTION_PAUSE, and ACTION_REGENERATE
    # never execute automatically in this batch — extend/investigate/pause
    # are inherently "do nothing but flag," and regenerate always requires a
    # human to review why the first candidate didn't work before a second
    # one is generated for the same page.

    evaluation.action_status = ACTION_STATUS_APPLIED
    return ActionOutcome(action=action, applied=True, note="Applied.")
