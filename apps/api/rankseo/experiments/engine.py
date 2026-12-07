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
from .statistics import assess_pretreatment_balance, evaluate_controlled_group, evaluate_single_page

RULE_VERSION = "experiment-2026.01-v2"

#: Senior-statistical-review addition: an experiment whose window keeps
#: extending because evidence stays insufficient is not allowed to keep
#: re-testing forever — each extension is a genuine new look at more data,
#: and testing repeatedly without a correction inflates the false-positive
#: rate the longer it continues ("premature repeated significance
#: testing"). After this many insufficient-evidence extensions, the
#: experiment is concluded as inconclusive and handed to a human instead
#: of being tested again.
MAX_WINDOW_EXTENSIONS = 2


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

    pretreatment_flags: list[str] = []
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

        # Senior-statistical-review additions: (a) were treatment and
        # control actually comparable before the change, and (b) does the
        # control group's own page-to-page variance, not just pooled
        # impression noise, support the uncertainty this result reports.
        balanced, balance_note = assess_pretreatment_balance(treatment_baseline, control_baseline)
        evidence["pretreatment_balance"] = balance_note
        if not balanced:
            pretreatment_flags.append(f"pretreatment_imbalance: {balance_note}")

        control_page_deltas = [
            (obs.ctr - base.ctr) for base, obs in zip(control_baselines, control_observations, strict=False)
            if base.ctr is not None and obs.ctr is not None
        ]
        result = evaluate_controlled_group(
            treatment_baseline, treatment_observation, control_baseline, control_observation,
            control_page_deltas=control_page_deltas,
        )
    else:
        result = evaluate_single_page(treatment_baseline, treatment_observation)

    contamination_flags = [*pretreatment_flags, *detect_contamination(
        session, experiment=experiment, treatment_baseline=treatment_baseline, treatment_observation=treatment_observation,
    )]
    decision = DECISION_EXPERIMENT_COMPROMISED if contamination_flags else result.decision
    evidence["statistical_notes"] = result.notes
    evidence["causal_claim"] = result.causal_claim

    # Senior-statistical-review addition: bound how many times an
    # unresolved experiment may keep extending and re-testing (see
    # MAX_WINDOW_EXTENSIONS) rather than allowing indefinite re-testing of
    # growing data to eventually cross significance by chance alone.
    if decision == DECISION_INSUFFICIENT_EVIDENCE:
        prior_extensions = session.execute(
            select(ExperimentEvaluation).where(ExperimentEvaluation.experiment_id == experiment.id, ExperimentEvaluation.decision == DECISION_INSUFFICIENT_EVIDENCE)
        ).scalars().all()
        if len(prior_extensions) >= MAX_WINDOW_EXTENSIONS:
            evidence["sequential_testing_note"] = (
                f"Reached the maximum of {MAX_WINDOW_EXTENSIONS} window extensions with evidence still "
                f"insufficient; concluding as inconclusive rather than continuing to re-test growing data "
                f"indefinitely (controls premature repeated significance testing)."
            )
            return _persist(
                session, experiment, decision=DECISION_INSUFFICIENT_EVIDENCE, effect_size=result.effect_size,
                z_score=result.z_score, confidence=result.confidence, contamination_flags=contamination_flags,
                evidence=evidence, actor=actor, auto_apply=False, extensions_exhausted=True,
            )

    return _persist(
        session, experiment, decision=decision, effect_size=result.effect_size, z_score=result.z_score,
        confidence=result.confidence, contamination_flags=contamination_flags, evidence=evidence,
        actor=actor, auto_apply=auto_apply,
    )


def _persist(
    session: Session, experiment: Experiment, *, decision: str, confidence: str, evidence: dict,
    actor: User | None, auto_apply: bool | None, effect_size: float | None = None, z_score: float | None = None,
    contamination_flags: list[str] | None = None, extensions_exhausted: bool = False,
) -> ExperimentEvaluation:
    if extensions_exhausted:
        action, reason = "investigate", (
            f"Reached the maximum of {MAX_WINDOW_EXTENSIONS} window extensions with evidence still insufficient; "
            f"handed to a human rather than extended again."
        )
    else:
        action, reason = decide_action(decision, consecutive_non_improved_count=experiment.consecutive_non_improved_count)

    evaluation = ExperimentEvaluation(
        workspace_id=experiment.workspace_id, experiment_id=experiment.id, decision=decision, effect_size=effect_size,
        z_score=z_score, confidence=confidence, contamination_flags=contamination_flags or [], evidence=evidence,
        rule_version=RULE_VERSION, proposed_action=action, action_note=reason,
    )
    session.add(evaluation)
    session.flush()

    if extensions_exhausted:
        # Concluded as inconclusive rather than extended again — status
        # moves out of "measuring" so a human sees it needs a look,
        # without silently re-testing the same growing dataset forever.
        experiment.status = EXPERIMENT_STATUS_EVALUATED
    elif decision == DECISION_CONTINUE_MONITORING:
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
