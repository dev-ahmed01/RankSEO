"""Phase 6 — the Experiments and Learning Intelligence HTTP surface.

Same tenancy pattern as every other router: ``SiteDep``/``SiteEditorDep``
resolve a site through the caller's membership, so a cross-tenant id 404s.
"""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import func, select

from ..db import utcnow
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error, validated_sort
from ..experiments.actions import apply_action
from ..experiments.engine import run_evaluation
from ..experiments.experiments import ExperimentCreationError, create_experiment
from ..models import (
    EXPERIMENT_STATUS_CANCELLED,
    Experiment,
    ExperimentEvaluation,
    LearningRecord,
    MetadataVersion,
    Page,
)
from ..schemas import (
    CreateExperimentRequest,
    EvaluateExperimentRequest,
    ExperimentEvaluationOut,
    ExperimentOut,
    LearningRecordOut,
    PageMeta,
    Paginated,
)

router = APIRouter(tags=["experiments"])

EXPERIMENT_SORTS = {"created_at": Experiment.created_at, "updated_at": Experiment.updated_at, "status": Experiment.status}


def _latest_evaluation(db: SessionDep, experiment_id: str) -> ExperimentEvaluation | None:
    return db.execute(
        select(ExperimentEvaluation).where(ExperimentEvaluation.experiment_id == experiment_id)
        .order_by(ExperimentEvaluation.created_at.desc()).limit(1)
    ).scalar_one_or_none()


def _experiment_out(db: SessionDep, row: Experiment) -> ExperimentOut:
    page = db.get(Page, row.page_id)
    latest = _latest_evaluation(db, row.id)
    out = ExperimentOut.model_validate(row)
    out.page_url = page.url if page else None
    out.latest_evaluation = ExperimentEvaluationOut.model_validate(latest) if latest else None
    return out


@router.post("/sites/{site_id}/experiments", response_model=ExperimentOut, status_code=201)
def create_experiment_route(payload: CreateExperimentRequest, context: SiteEditorDep, db: SessionDep) -> ExperimentOut:
    page = db.get(Page, payload.page_id)
    if page is None or page.site_id != context.id:
        raise api_error(404, "page_not_found", "Page not found.")
    version = db.get(MetadataVersion, payload.metadata_version_id)
    if version is None or version.site_id != context.id:
        raise api_error(404, "metadata_version_not_found", "Metadata version not found.")
    for control_id in payload.control_page_ids:
        control_page = db.get(Page, control_id)
        if control_page is None or control_page.site_id != context.id:
            raise api_error(422, "invalid_control_page", f"Control page {control_id} does not belong to this site.", field="control_page_ids")

    try:
        experiment = create_experiment(
            db, site=context.site, page=page, metadata_version=version, experiment_type=payload.experiment_type,
            mode=payload.mode, control_page_ids=payload.control_page_ids or None, observation_days=payload.observation_days,
            actor=context.workspace.principal.user,
        )
    except ExperimentCreationError as exc:
        raise api_error(422, "invalid_experiment", str(exc)) from exc
    db.commit()
    return _experiment_out(db, experiment)


@router.get("/sites/{site_id}/experiments", response_model=Paginated[ExperimentOut])
def list_experiments(
    context: SiteDep, db: SessionDep, paging: PaginationDep, status_filter: str | None = None, page_id: str | None = None,
) -> Paginated[ExperimentOut]:
    sort_field = validated_sort(paging, EXPERIMENT_SORTS, "updated_at")
    filters = [Experiment.site_id == context.id]
    if status_filter:
        filters.append(Experiment.status.in_([s.strip() for s in status_filter.split(",") if s.strip()]))
    if page_id:
        filters.append(Experiment.page_id == page_id)
    total = db.execute(select(func.count(Experiment.id)).where(*filters)).scalar_one()
    column = EXPERIMENT_SORTS[sort_field]
    ordered = column.desc() if paging.order == "desc" else column.asc()
    rows = list(db.execute(select(Experiment).where(*filters).order_by(ordered, Experiment.id.asc()).limit(paging.limit).offset(paging.offset)).scalars())
    return Paginated[ExperimentOut](
        items=[_experiment_out(db, row) for row in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort=sort_field, order=paging.order),
    )


def _get_experiment(db: SessionDep, context: SiteDep, experiment_id: str) -> Experiment:
    row = db.execute(select(Experiment).where(Experiment.id == experiment_id, Experiment.site_id == context.id)).scalar_one_or_none()
    if row is None:
        raise api_error(404, "experiment_not_found", "Experiment not found.")
    return row


@router.get("/sites/{site_id}/experiments/{experiment_id}", response_model=ExperimentOut)
def get_experiment(experiment_id: str, context: SiteDep, db: SessionDep) -> ExperimentOut:
    return _experiment_out(db, _get_experiment(db, context, experiment_id))


@router.get("/sites/{site_id}/experiments/{experiment_id}/evaluations", response_model=list[ExperimentEvaluationOut])
def list_evaluations(experiment_id: str, context: SiteDep, db: SessionDep) -> list[ExperimentEvaluationOut]:
    _get_experiment(db, context, experiment_id)
    rows = db.execute(
        select(ExperimentEvaluation).where(ExperimentEvaluation.experiment_id == experiment_id).order_by(ExperimentEvaluation.created_at.desc())
    ).scalars()
    return [ExperimentEvaluationOut.model_validate(r) for r in rows]


@router.post("/sites/{site_id}/experiments/{experiment_id}/evaluate", response_model=ExperimentEvaluationOut)
def evaluate_experiment(experiment_id: str, payload: EvaluateExperimentRequest, context: SiteEditorDep, db: SessionDep) -> ExperimentEvaluationOut:
    experiment = _get_experiment(db, context, experiment_id)
    if experiment.status == EXPERIMENT_STATUS_CANCELLED:
        raise api_error(409, "experiment_cancelled", "This experiment has been cancelled.")
    evaluation = run_evaluation(db, experiment=experiment, actor=context.workspace.principal.user, auto_apply=payload.auto_apply)
    db.commit()
    return ExperimentEvaluationOut.model_validate(evaluation)


@router.post("/sites/{site_id}/experiments/{experiment_id}/evaluations/{evaluation_id}/apply", response_model=ExperimentEvaluationOut)
def apply_evaluation_action(experiment_id: str, evaluation_id: str, context: SiteEditorDep, db: SessionDep) -> ExperimentEvaluationOut:
    """A human explicitly applying a pending proposed action — always
    allowed regardless of the site's automation setting, which only governs
    whether this happens *without* a human click."""
    experiment = _get_experiment(db, context, experiment_id)
    evaluation = db.execute(
        select(ExperimentEvaluation).where(ExperimentEvaluation.id == evaluation_id, ExperimentEvaluation.experiment_id == experiment.id)
    ).scalar_one_or_none()
    if evaluation is None:
        raise api_error(404, "evaluation_not_found", "Evaluation not found.")
    if evaluation.action_status != "pending":
        raise api_error(409, "action_already_resolved", f"This action was already {evaluation.action_status}.")
    outcome = apply_action(db, experiment=experiment, evaluation=evaluation, actor=context.workspace.principal.user, auto_apply=True)
    if outcome.applied:
        evaluation.action_applied_at = utcnow()
        evaluation.action_applied_by_id = context.workspace.principal.user.id
    db.commit()
    return ExperimentEvaluationOut.model_validate(evaluation)


@router.post("/sites/{site_id}/experiments/{experiment_id}/cancel", response_model=ExperimentOut)
def cancel_experiment(experiment_id: str, context: SiteEditorDep, db: SessionDep) -> ExperimentOut:
    experiment = _get_experiment(db, context, experiment_id)
    experiment.status = EXPERIMENT_STATUS_CANCELLED
    db.commit()
    return _experiment_out(db, experiment)


@router.get("/sites/{site_id}/learning", response_model=list[LearningRecordOut])
def list_learning_records(context: SiteDep, db: SessionDep, dimension_type: str | None = None) -> list[LearningRecordOut]:
    filters = [LearningRecord.site_id == context.id]
    if dimension_type:
        filters.append(LearningRecord.dimension_type == dimension_type)
    rows = db.execute(select(LearningRecord).where(*filters).order_by(LearningRecord.dimension_type, LearningRecord.dimension_key)).scalars()
    return [LearningRecordOut.model_validate(r) for r in rows]
