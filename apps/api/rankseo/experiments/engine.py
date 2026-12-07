"""Orchestrates one evaluation run of one experiment: window-completeness
check -> metric aggregation -> contamination check -> statistical decision
-> learning update -> adaptive action (proposed, and applied only when
authorised or explicitly requested by a human).
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..db import utcnow
from ..intelligence.relevance import BusinessFacts
from ..models import (
    DECISION_CONTINUE_MONITORING,
    DECISION_EXPERIMENT_COMPROMISED,
    DECISION_IMPROVED,
    DECISION_INSUFFICIENT_EVIDENCE,
    EXPERIMENT_STATUS_COMPROMISED,
    EXPERIMENT_STATUS_CONCLUDED,
    EXPERIMENT_STATUS_EVALUATED,
    GROUP_ROLE_CONTROL,
    LEARNING_ELIGIBLE_DECISIONS,
    MODE_CONTROLLED_GROUP,
    BusinessProfile,
    Experiment,
    ExperimentEvaluation,
    ExperimentGroupMember,
    MetadataCandidate,
    MetadataVersion,
    Page,
    Site,
    User,
)
from ..optimisation.profile import classify_page_category
from . import learning
from .actions import apply_action, automation_is_authorised, decide_action
from .contamination import detect_contamination
from .metrics import WindowMetrics, aggregate_window
from .scheduling import is_window_complete
from .statistics import evaluate_controlled_group, evaluate_single_page

RULE_VERSION = "experiment-2026.01-v1"


def _combine(windows: list[WindowMetrics], start, end) -> WindowMetrics:
    return WindowMetrics(
        start=start, end=end, clicks=sum(w.clicks for w in windows), impressions=sum(w.impressions for w in windows),
        sum_position=sum(w.sum_position for w in windows),
    )


def run_evaluation(
    session: Session, *, experiment: Experiment, actor: User | None = None, auto_apply: bool | None = None,
    today=None,
) -> ExperimentEvaluation:
    site = session.get(Site, experiment.site_id)
    page = session.get(Page, experiment.page_id)

    if not is_window_complete(experiment.observation_end, today=today):
        return _persist(
            session, experiment, decision=DECISION_CONTINUE_MONITORING, confidence="insufficient_evidence",
            evidence={"reason": "observation window not yet complete", "observation_end": experiment.observation_end.isoformat()},
            actor=actor, auto_apply=False,
        )

    treatment_baseline = aggregate_window(session, site_id=site.id, page_url=page.url, start=experiment.baseline_start, end=experiment.baseline_end)
    treatment_observation = aggregate_window(session, site_id=site.id, page_url=page.url, start=experiment.observation_start, end=experiment.observation_end)

    evidence: dict[str, object] = {
        "treatment_baseline": treatment_baseline.as_dict(), "treatment_observation": treatment_observation.as_dict(),
    }

    if experiment.mode == MODE_CONTROLLED_GROUP:
        control_page_ids = [
            m.page_id for m in session.execute(
                select(ExperimentGroupMember).where(ExperimentGroupMember.experiment_id == experiment.id, ExperimentGroupMember.role == GROUP_ROLE_CONTROL)
            ).scalars()
        ]
        control_pages = [session.get(Page, pid) for pid in control_page_ids]
        control_baselines = [aggregate_window(session, site_id=site.id, page_url=p.url, start=experiment.baseline_start, end=experiment.baseline_end) for p in control_pages if p]
        control_observations = [aggregate_window(session, site_id=site.id, page_url=p.url, start=experiment.observation_start, end=experiment.observation_end) for p in control_pages if p]
        control_baseline = _combine(control_baselines, experiment.baseline_start, experiment.baseline_end)
        control_observation = _combine(control_observations, experiment.observation_start, experiment.observation_end)
        evidence["control_baseline"] = control_baseline.as_dict()
        evidence["control_observation"] = control_observation.as_dict()
        result = evaluate_controlled_group(treatment_baseline, treatment_observation, control_baseline, control_observation)
    else:
        result = evaluate_single_page(treatment_baseline, treatment_observation)

    contamination_flags = detect_contamination(session, experiment=experiment, treatment_baseline=treatment_baseline, treatment_observation=treatment_observation)
    decision = DECISION_EXPERIMENT_COMPROMISED if contamination_flags else result.decision
    evidence["statistical_notes"] = result.notes

    return _persist(
        session, experiment, decision=decision, effect_size=result.effect_size, z_score=result.z_score,
        confidence=result.confidence, contamination_flags=contamination_flags, evidence=evidence,
        actor=actor, auto_apply=auto_apply,
    )


def _persist(
    session: Session, experiment: Experiment, *, decision: str, confidence: str, evidence: dict,
    actor: User | None, auto_apply: bool | None, effect_size: float | None = None, z_score: float | None = None,
    contamination_flags: list[str] | None = None,
) -> ExperimentEvaluation:
    action, reason = decide_action(decision, consecutive_non_improved_count=experiment.consecutive_non_improved_count)

    evaluation = ExperimentEvaluation(
        workspace_id=experiment.workspace_id, experiment_id=experiment.id, decision=decision, effect_size=effect_size,
        z_score=z_score, confidence=confidence, contamination_flags=contamination_flags or [], evidence=evidence,
        rule_version=RULE_VERSION, proposed_action=action, action_note=reason,
    )
    session.add(evaluation)
    session.flush()

    if decision == DECISION_CONTINUE_MONITORING:
        pass  # status stays measuring; nothing else to update yet
    elif decision == DECISION_INSUFFICIENT_EVIDENCE:
        experiment.observation_end = experiment.observation_end + timedelta(days=experiment.observation_days)
    elif decision == DECISION_EXPERIMENT_COMPROMISED:
        experiment.status = EXPERIMENT_STATUS_COMPROMISED
    else:
        experiment.status = EXPERIMENT_STATUS_EVALUATED
        experiment.consecutive_non_improved_count = (
            0 if decision == DECISION_IMPROVED else experiment.consecutive_non_improved_count + 1
        )

    if decision in LEARNING_ELIGIBLE_DECISIONS:
        page = session.get(Page, experiment.page_id)
        strategy = None
        if experiment.metadata_version_id:
            version = session.get(MetadataVersion, experiment.metadata_version_id)
            candidate = session.get(MetadataCandidate, version.candidate_id) if version and version.candidate_id else None
            strategy = candidate.strategy if candidate else None
        page_category = None
        if page:
            profile_row = session.execute(select(BusinessProfile).where(BusinessProfile.site_id == experiment.site_id)).scalar_one_or_none()
            page_category = classify_page_category(page, BusinessFacts.from_profile(profile_row))
        learning.record_outcome(session, workspace_id=experiment.workspace_id, site_id=experiment.site_id, strategy=strategy, page_category=page_category, decision=decision)

    if decision not in (DECISION_CONTINUE_MONITORING, DECISION_INSUFFICIENT_EVIDENCE):
        resolved_auto_apply = automation_is_authorised(session, site_id=experiment.site_id) if auto_apply is None else auto_apply
        outcome = apply_action(session, experiment=experiment, evaluation=evaluation, actor=actor, auto_apply=resolved_auto_apply)
        if outcome.applied:
            evaluation.action_applied_at = utcnow()
            evaluation.action_applied_by_id = actor.id if actor else None
            if evaluation.proposed_action in ("retain", "restore"):
                experiment.status = EXPERIMENT_STATUS_CONCLUDED
                experiment.concluded_at = utcnow()

    record_audit(
        session, workspace_id=experiment.workspace_id, action="experiment.evaluated", actor=actor,
        target_type="experiment", target_id=experiment.id,
        summary=f"Experiment evaluated: {decision} -> proposed {evaluation.proposed_action}",
        metadata={"decision": decision, "effect_size": effect_size},
    )
    session.flush()
    return evaluation
