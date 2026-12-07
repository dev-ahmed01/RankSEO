"""Experiment creation: turning a published (or about-to-be-measured)
metadata change into a tracked comparison."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from ..models import (
    EXPERIMENT_STATUS_MEASURING,
    GROUP_ROLE_CONTROL,
    GROUP_ROLE_TREATMENT,
    MODE_CONTROLLED_GROUP,
    MODE_SINGLE_PAGE_OBSERVATIONAL,
    Experiment,
    ExperimentGroupMember,
    MetadataVersion,
    Page,
    Site,
    User,
)
from .scheduling import DEFAULT_OBSERVATION_DAYS


class ExperimentCreationError(ValueError):
    pass


def _windows_from_version(metadata_version: MetadataVersion, observation_days: int) -> tuple[date, date, date, date]:
    if metadata_version.deployed_at is None:
        raise ExperimentCreationError("This metadata version has not been deployed yet; it has no observation start date.")
    deployed_date = metadata_version.deployed_at.date()
    baseline_end = deployed_date - timedelta(days=1)
    baseline_start = baseline_end - timedelta(days=observation_days - 1)
    observation_start = deployed_date
    observation_end = deployed_date + timedelta(days=observation_days - 1)
    return baseline_start, baseline_end, observation_start, observation_end


def create_experiment(
    session: Session, *, site: Site, page: Page, metadata_version: MetadataVersion, experiment_type: str,
    mode: str = MODE_SINGLE_PAGE_OBSERVATIONAL, control_page_ids: list[str] | None = None,
    observation_days: int = DEFAULT_OBSERVATION_DAYS, actor: User | None = None,
) -> Experiment:
    if mode == MODE_CONTROLLED_GROUP and not control_page_ids:
        raise ExperimentCreationError("A controlled-group experiment needs at least one control page.")
    if mode == MODE_CONTROLLED_GROUP and page.id in control_page_ids:
        raise ExperimentCreationError("The treatment page cannot also be one of its own control pages.")

    baseline_start, baseline_end, observation_start, observation_end = _windows_from_version(metadata_version, observation_days)

    experiment = Experiment(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id,
        recommendation_id=metadata_version.recommendation_id, metadata_version_id=metadata_version.id,
        experiment_type=experiment_type, mode=mode, status=EXPERIMENT_STATUS_MEASURING,
        baseline_start=baseline_start, baseline_end=baseline_end, observation_start=observation_start,
        observation_end=observation_end, observation_days=observation_days,
        created_by_id=actor.id if actor else None,
    )
    session.add(experiment)
    session.flush()

    if mode == MODE_CONTROLLED_GROUP:
        session.add(ExperimentGroupMember(workspace_id=site.workspace_id, experiment_id=experiment.id, page_id=page.id, role=GROUP_ROLE_TREATMENT))
        for control_id in control_page_ids or []:
            session.add(ExperimentGroupMember(workspace_id=site.workspace_id, experiment_id=experiment.id, page_id=control_id, role=GROUP_ROLE_CONTROL))
        session.flush()

    return experiment
