"""Detect reasons an experiment's result cannot be cleanly attributed to
the metadata change under test. Any non-empty result forces the decision
to ``experiment_compromised`` regardless of what the numbers otherwise say
— a clean-looking effect computed from a contaminated experiment is worse
than no result at all.
"""

from __future__ import annotations

from datetime import datetime, time, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import GROUP_ROLE_CONTROL, Experiment, ExperimentGroupMember, MetadataVersion, Page
from .metrics import WindowMetrics

#: A heuristic, not a Google-confirmed causal threshold: an average-position
#: swing at least this large during the observation window suggests a
#: ranking-driven confound (a core update, a backlink event, a competitor
#: change) rather than the metadata wording itself driving any CTR change.
POSITION_SHIFT_CONTAMINATION_THRESHOLD = 3.0


def detect_contamination(
    session: Session, *, experiment: Experiment, treatment_baseline: WindowMetrics, treatment_observation: WindowMetrics,
) -> list[str]:
    flags: list[str] = []

    base_position, obs_position = treatment_baseline.avg_position, treatment_observation.avg_position
    if base_position is not None and obs_position is not None:
        shift = obs_position - base_position
        if abs(shift) >= POSITION_SHIFT_CONTAMINATION_THRESHOLD:
            flags.append(
                f"large_position_shift: average position moved from {base_position:.1f} to {obs_position:.1f} "
                f"during the observation window — a ranking-driven confound may be present, independent of the "
                f"metadata wording under test."
            )

    members = list(
        session.execute(
            select(ExperimentGroupMember).where(
                ExperimentGroupMember.experiment_id == experiment.id, ExperimentGroupMember.role == GROUP_ROLE_CONTROL
            )
        ).scalars()
    )
    observation_start_dt = datetime.combine(experiment.observation_start, time.min, tzinfo=timezone.utc)
    for member in members:
        changed = session.execute(
            select(MetadataVersion).where(
                MetadataVersion.page_id == member.page_id,
                MetadataVersion.deployed_at.isnot(None),
                MetadataVersion.deployed_at >= observation_start_dt,
            )
        ).first()
        if changed is not None:
            page = session.get(Page, member.page_id)
            flags.append(
                f"control_group_contaminated: {page.url if page else member.page_id} (a control page) itself "
                f"received a metadata change during the observation window."
            )

    return flags
