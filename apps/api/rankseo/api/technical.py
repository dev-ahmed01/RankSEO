"""Phase 7: technical SEO audits, issues, and the health score."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, status
from sqlalchemy import func, or_, select

from ..audit import record_audit
from ..db import utcnow
from ..deps import PaginationDep, SessionDep, SiteDep, SiteEditorDep, api_error, validated_sort
from ..jobs import DuplicateJobError, enqueue
from ..models import (
    TECH_ISSUE_RESOLVED,
    TECH_ISSUE_STATES,
    Page,
    TechnicalAuditRun,
    TechnicalHealthSnapshot,
    TechnicalIssue,
)
from ..schemas import (
    BulkUpdateTechnicalIssueRequest,
    DataProvenance,
    PageMeta,
    PageOut,
    Paginated,
    TechnicalAuditRunOut,
    TechnicalHealthCategoryOut,
    TechnicalHealthOut,
    TechnicalIssueDetailOut,
    TechnicalIssueOut,
    UpdateTechnicalIssueRequest,
)
from ..tasks import JOB_TECHNICAL_AUDIT
from ..technical.scoring import CATEGORY_WEIGHTS, compute_health_score

log = logging.getLogger(__name__)
router = APIRouter(tags=["technical"])

ISSUE_SORTS = {
    "severity": TechnicalIssue.severity,
    "affected_page_count": TechnicalIssue.affected_page_count,
    "first_detected_at": TechnicalIssue.first_detected_at,
    "last_detected_at": TechnicalIssue.last_detected_at,
    "status": TechnicalIssue.status,
}

# Allowed status transitions, mirroring the richer Phase 7 lifecycle from
# CLAUDE.md: Detected -> Reviewed -> Fix Proposed -> Approved -> Applied ->
# Verified -> Resolved, with False positive / Accepted risk / Deferred /
# Failed remediation reachable from any open state, and Resolved/Dismissed
# states reopenable back to Detected (handled by the audit engine itself on
# recurrence, not by this endpoint - a human reopening manually is also
# allowed here).
_FORWARD = {
    "detected": {"reviewed", "false_positive", "accepted_risk", "deferred"},
    "reviewed": {"fix_proposed", "false_positive", "accepted_risk", "deferred", "detected"},
    "fix_proposed": {"approved", "reviewed", "false_positive", "deferred"},
    "approved": {"applied", "fix_proposed", "deferred"},
    "applied": {"verified", "failed_remediation", "approved"},
    "verified": {"resolved", "failed_remediation"},
    "failed_remediation": {"fix_proposed", "deferred", "accepted_risk"},
    "resolved": {"detected", "reviewed"},
    "false_positive": {"detected", "reviewed"},
    "accepted_risk": {"detected", "reviewed"},
    "deferred": {"detected", "reviewed", "fix_proposed"},
}


def _provenance(context: SiteDep, rows: int | None = None) -> DataProvenance:
    return DataProvenance(
        source="technical_audit",
        is_demo_data=context.workspace.is_demo,
        grain="page",
        rows=rows,
        caveats=[
            "This is RankSEO's own deterministic rule audit of the current crawl inventory, not a Google "
            "report. A rule finding is not proof Google treats the page the same way.",
            "Resolving a technical issue is not proof of an organic traffic improvement - see the "
            "Experiments module for that.",
        ],
    )


@router.get("/sites/{site_id}/technical/issues", response_model=Paginated[TechnicalIssueOut])
def list_technical_issues(
    context: SiteDep,
    db: SessionDep,
    paging: PaginationDep,
    search: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status", max_length=200),
    category: str | None = Query(default=None, max_length=40),
    severity: str | None = Query(default=None, max_length=20),
    rule_id: str | None = Query(default=None, max_length=80),
    page_id: str | None = None,
) -> Paginated[TechnicalIssueOut]:
    sort_field = validated_sort(paging, ISSUE_SORTS, "severity")
    filters = [TechnicalIssue.site_id == context.id, TechnicalIssue.workspace_id == context.workspace_id]
    if status_filter:
        statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
        unknown = [s for s in statuses if s not in TECH_ISSUE_STATES]
        if unknown:
            raise api_error(422, "invalid_status", f"Unknown status: {', '.join(unknown)}.", field="status")
        filters.append(TechnicalIssue.status.in_(statuses))
    if category:
        filters.append(TechnicalIssue.category == category)
    if severity:
        filters.append(TechnicalIssue.severity == severity)
    if rule_id:
        filters.append(TechnicalIssue.rule_id == rule_id)
    if page_id:
        filters.append(
            or_(TechnicalIssue.page_id == page_id, TechnicalIssue.affected_page_ids.contains([page_id]))
        )
    if search:
        needle = f"%{search.strip().lower()}%"
        filters.append(or_(func.lower(TechnicalIssue.title).like(needle), func.lower(TechnicalIssue.page_url).like(needle)))

    total = db.execute(select(func.count(TechnicalIssue.id)).where(*filters)).scalar_one()
    column = ISSUE_SORTS[sort_field]
    ordered = column.desc().nullslast() if paging.order == "desc" else column.asc().nullsfirst()
    rows = list(
        db.execute(
            select(TechnicalIssue).where(*filters).order_by(ordered, TechnicalIssue.id.asc())
            .limit(paging.limit).offset(paging.offset)
        ).scalars()
    )
    return Paginated[TechnicalIssueOut](
        items=[TechnicalIssueOut.model_validate(row) for row in rows],
        meta=PageMeta(
            total=int(total), limit=paging.limit, offset=paging.offset,
            has_more=paging.offset + len(rows) < int(total), sort=sort_field, order=paging.order,
        ),
    )


@router.get("/sites/{site_id}/technical/issues/{issue_id}", response_model=TechnicalIssueDetailOut)
def get_technical_issue(issue_id: str, context: SiteDep, db: SessionDep) -> TechnicalIssueDetailOut:
    issue = db.execute(
        select(TechnicalIssue).where(
            TechnicalIssue.id == issue_id, TechnicalIssue.site_id == context.id, TechnicalIssue.workspace_id == context.workspace_id
        )
    ).scalar_one_or_none()
    if issue is None:
        raise api_error(404, "technical_issue_not_found", "Technical issue not found.")
    page = db.get(Page, issue.page_id) if issue.page_id else None
    return TechnicalIssueDetailOut(
        issue=TechnicalIssueOut.model_validate(issue),
        page=PageOut.model_validate(page) if page else None,
        provenance=_provenance(context),
    )


def _apply_transition(db: SessionDep, context, issue: TechnicalIssue, new_status: str, note: str | None) -> None:
    previous = issue.status
    if new_status != previous:
        allowed = _FORWARD.get(previous, set())
        if new_status not in allowed:
            raise api_error(
                409, "invalid_transition",
                f"Cannot move a technical issue from '{previous}' to '{new_status}'. Allowed: {', '.join(sorted(allowed)) or 'none'}.",
                field="status",
            )
    issue.status = new_status
    if note:
        issue.status_note = note.strip()[:2000]
    issue.status_changed_at = utcnow()
    issue.status_changed_by_id = context.workspace.principal.user.id
    if new_status == TECH_ISSUE_RESOLVED:
        issue.resolved_at = utcnow()
    record_audit(
        db, workspace_id=context.workspace_id, action=f"technical_issue.{new_status}",
        actor=context.workspace.principal.user, target_type="technical_issue", target_id=issue.id,
        summary=f"{issue.title} -> {new_status}", previous_value={"status": previous}, new_value={"status": new_status},
    )


@router.patch("/sites/{site_id}/technical/issues/{issue_id}", response_model=TechnicalIssueOut)
def update_technical_issue(
    issue_id: str, payload: UpdateTechnicalIssueRequest, context: SiteEditorDep, db: SessionDep
) -> TechnicalIssueOut:
    issue = db.execute(
        select(TechnicalIssue).where(
            TechnicalIssue.id == issue_id, TechnicalIssue.site_id == context.id, TechnicalIssue.workspace_id == context.workspace_id
        )
    ).scalar_one_or_none()
    if issue is None:
        raise api_error(404, "technical_issue_not_found", "Technical issue not found.")
    _apply_transition(db, context, issue, payload.status, payload.note)
    if payload.assigned_user_id is not None:
        issue.assigned_user_id = payload.assigned_user_id or None
    db.commit()
    return TechnicalIssueOut.model_validate(issue)


@router.post("/sites/{site_id}/technical/issues/bulk")
def bulk_update_technical_issues(
    payload: BulkUpdateTechnicalIssueRequest, context: SiteEditorDep, db: SessionDep
) -> dict[str, object]:
    rows = list(
        db.execute(
            select(TechnicalIssue).where(
                TechnicalIssue.site_id == context.id, TechnicalIssue.workspace_id == context.workspace_id,
                TechnicalIssue.id.in_(payload.ids[:500]),
            )
        ).scalars()
    )
    found = {row.id for row in rows}
    updated: list[str] = []
    skipped: list[dict[str, str]] = []
    for row in rows:
        allowed = _FORWARD.get(row.status, set())
        if payload.status != row.status and payload.status not in allowed:
            skipped.append({"id": row.id, "reason": f"cannot move from {row.status}"})
            continue
        _apply_transition(db, context, row, payload.status, payload.note)
        updated.append(row.id)
    for missing in [i for i in payload.ids if i not in found]:
        skipped.append({"id": missing, "reason": "not found in this site"})
    db.commit()
    return {"updated": updated, "updated_count": len(updated), "skipped": skipped}


@router.get("/sites/{site_id}/technical/audits", response_model=list[TechnicalAuditRunOut])
def list_technical_audits(context: SiteDep, db: SessionDep, limit: int = Query(default=20, ge=1, le=100)) -> list[TechnicalAuditRunOut]:
    rows = db.execute(
        select(TechnicalAuditRun)
        .where(TechnicalAuditRun.site_id == context.id, TechnicalAuditRun.workspace_id == context.workspace_id)
        .order_by(TechnicalAuditRun.started_at.desc()).limit(limit)
    ).scalars()
    return [TechnicalAuditRunOut.model_validate(row) for row in rows]


@router.post("/sites/{site_id}/technical/audits", status_code=status.HTTP_202_ACCEPTED)
def start_technical_audit(context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    try:
        job = enqueue(
            db, kind=JOB_TECHNICAL_AUDIT, workspace_id=context.workspace_id, site_id=context.id,
            payload={"trigger": "manual"}, idempotency_key=f"technical_audit:{context.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(409, "audit_already_queued", "A technical audit for this site is already queued or running.", hint=f"Existing job: {exc.existing.id}") from exc
    record_audit(
        db, workspace_id=context.workspace_id, action="technical_audit.queued", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary="Queued a technical audit",
    )
    db.commit()
    return {"job_id": job.id, "status": job.status}


@router.get("/sites/{site_id}/technical/health", response_model=TechnicalHealthOut)
def get_technical_health(context: SiteDep, db: SessionDep, history_limit: int = Query(default=30, ge=1, le=180)) -> TechnicalHealthOut:
    result = compute_health_score(db, site_id=context.id, workspace_id=context.workspace_id)
    history_rows = db.execute(
        select(TechnicalHealthSnapshot)
        .where(TechnicalHealthSnapshot.site_id == context.id, TechnicalHealthSnapshot.workspace_id == context.workspace_id)
        .order_by(TechnicalHealthSnapshot.created_at.desc()).limit(history_limit)
    ).scalars()
    history = [
        {"created_at": row.created_at.isoformat(), "overall_score": row.overall_score}
        for row in history_rows
    ]
    return TechnicalHealthOut(
        overall_score=result.overall_score,
        categories={
            k: TechnicalHealthCategoryOut(score=v.score, deduction=v.deduction, open_issue_count=v.open_issue_count, weight=CATEGORY_WEIGHTS[k])
            for k, v in result.categories.items()
        },
        coverage=result.coverage,
        is_provisional=result.is_provisional,
        rule_version=result.rule_version,
        history=list(reversed(history)),
    )
