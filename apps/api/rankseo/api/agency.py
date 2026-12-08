"""Phase 11.1/11.2/11.3: agency platform.

No new tenancy model - see AgencyClientLink's own docstring in models.py.
Every read here still re-checks the requesting user's real Membership in
each client workspace individually; a link alone never grants access.
"""

from __future__ import annotations

from fastapi import APIRouter, Response
from sqlalchemy import func, select

from ..audit import record_audit
from ..deps import SessionDep, WorkspaceDep, WorkspaceOwnerDep, api_error
from ..models import (
    OPP_NEW,
    OPP_REVIEWING,
    WORKSPACE_KIND_AGENCY,
    AgencyClientLink,
    AuditEvent,
    ConnectorInstallation,
    Experiment,
    Membership,
    Opportunity,
    Site,
    TechnicalHealthSnapshot,
    Workspace,
)
from ..schemas import AgencyClientOut, AgencyClientSummaryOut, AgencyDashboardOut, LinkClientRequest

router = APIRouter(tags=["agency"])


def _client_workspaces_visible_to(db: SessionDep, *, agency_workspace_id: str, user_id: str) -> list[Workspace]:
    """Every client linked to the agency that this SPECIFIC user also has
    a real membership in - the actual access-control join, not a trust of
    the link table alone."""
    rows = db.execute(
        select(Workspace)
        .join(AgencyClientLink, AgencyClientLink.client_workspace_id == Workspace.id)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(AgencyClientLink.agency_workspace_id == agency_workspace_id, AgencyClientLink.status == "active", Membership.user_id == user_id)
    ).scalars().all()
    return list(rows)


@router.post("/workspaces/{workspace_id}/agency/clients", response_model=AgencyClientOut)
def link_client(payload: LinkClientRequest, context: WorkspaceOwnerDep, db: SessionDep) -> AgencyClientOut:
    if context.workspace.kind != WORKSPACE_KIND_AGENCY:
        raise api_error(409, "not_an_agency_workspace", "Only an agency-kind workspace can manage client links.")
    client = db.get(Workspace, payload.client_workspace_id)
    if client is None:
        raise api_error(404, "client_workspace_not_found", "Client workspace not found.")
    # Require the linking user to already hold a real Membership in the
    # target workspace - without this, any agency owner could link to
    # an arbitrary workspace by id with no consent from it, which would
    # both disclose that workspace's name in the response and register a
    # bookkeeping relationship it never agreed to. The intended flow is
    # the client inviting an agency teammate as editor/viewer first; this
    # just formalises that into the agency's consolidated view, never
    # grants new access on its own (see _client_workspaces_visible_to).
    own_membership = db.execute(
        select(Membership).where(Membership.workspace_id == client.id, Membership.user_id == context.principal.user.id)
    ).scalar_one_or_none()
    if own_membership is None:
        raise api_error(
            403, "no_membership_in_client_workspace",
            "You must already be a member of the client workspace before linking it here - ask the client to add you first.",
        )
    existing = db.execute(
        select(AgencyClientLink).where(AgencyClientLink.agency_workspace_id == context.id, AgencyClientLink.client_workspace_id == client.id)
    ).scalar_one_or_none()
    link = existing or AgencyClientLink(agency_workspace_id=context.id, client_workspace_id=client.id, added_by_id=context.principal.user.id)
    link.status = "active"
    if existing is None:
        db.add(link)
    db.flush()
    record_audit(db, workspace_id=context.id, action="agency.client_linked", actor=context.principal.user, target_type="workspace", target_id=client.id, summary=f"Linked client workspace {client.name}")
    db.commit()
    return AgencyClientOut(id=link.id, client_workspace_id=client.id, client_workspace_name=client.name, status=link.status)


@router.delete("/workspaces/{workspace_id}/agency/clients/{client_workspace_id}", status_code=204)
def unlink_client(client_workspace_id: str, context: WorkspaceOwnerDep, db: SessionDep) -> None:
    link = db.execute(
        select(AgencyClientLink).where(AgencyClientLink.agency_workspace_id == context.id, AgencyClientLink.client_workspace_id == client_workspace_id)
    ).scalar_one_or_none()
    if link is None:
        raise api_error(404, "link_not_found", "No such client link.")
    link.status = "removed"
    db.commit()


@router.get("/workspaces/{workspace_id}/agency/dashboard", response_model=AgencyDashboardOut)
def agency_dashboard(context: WorkspaceDep, db: SessionDep) -> AgencyDashboardOut:
    if context.workspace.kind != WORKSPACE_KIND_AGENCY:
        raise api_error(409, "not_an_agency_workspace", "Only an agency-kind workspace has a consolidated dashboard.")
    clients = _client_workspaces_visible_to(db, agency_workspace_id=context.id, user_id=context.principal.user.id)

    summaries: list[AgencyClientSummaryOut] = []
    for client in clients:
        site_ids = list(db.execute(select(Site.id).where(Site.workspace_id == client.id)).scalars())
        site_count = len(site_ids)
        pending_opportunities = db.execute(
            select(func.count(Opportunity.id)).where(Opportunity.workspace_id == client.id, Opportunity.status.in_([OPP_NEW, OPP_REVIEWING]))
        ).scalar_one() if site_ids else 0
        active_experiments = db.execute(
            select(func.count(Experiment.id)).where(Experiment.workspace_id == client.id, Experiment.status == "measuring")
        ).scalar_one() if site_ids else 0
        avg_health = db.execute(
            select(func.avg(TechnicalHealthSnapshot.overall_score)).where(TechnicalHealthSnapshot.workspace_id == client.id)
        ).scalar_one() if site_ids else None
        connected_count = db.execute(
            select(func.count(ConnectorInstallation.id)).where(ConnectorInstallation.workspace_id == client.id, ConnectorInstallation.status == "connected")
        ).scalar_one() if site_ids else 0
        last_activity = db.execute(
            select(func.max(AuditEvent.created_at)).where(AuditEvent.workspace_id == client.id)
        ).scalar_one()
        summaries.append(AgencyClientSummaryOut(
            workspace_id=client.id, workspace_name=client.name, site_count=site_count,
            pending_opportunities=int(pending_opportunities or 0), active_experiments=int(active_experiments or 0),
            avg_technical_health=round(avg_health, 1) if avg_health is not None else None,
            connectors_connected=int(connected_count or 0), last_activity_at=last_activity,
        ))
    return AgencyDashboardOut(clients=summaries)


@router.get("/workspaces/{workspace_id}/agency/clients/{client_workspace_id}/report.csv")
def client_report_csv(client_workspace_id: str, context: WorkspaceDep, db: SessionDep) -> Response:
    """One real client, one real export - reuses the same per-site ROI
    CSV data this codebase already builds for Phase 10, scoped to every
    site in the client workspace the requester actually has access to."""
    if context.workspace.kind != WORKSPACE_KIND_AGENCY:
        raise api_error(409, "not_an_agency_workspace", "Only an agency workspace can generate a client report this way.")
    visible = {w.id for w in _client_workspaces_visible_to(db, agency_workspace_id=context.id, user_id=context.principal.user.id)}
    if client_workspace_id not in visible:
        raise api_error(404, "client_not_accessible", "This client is not linked, or you do not have access to it.")

    from datetime import date, timedelta

    from ..revenue.reporting import build_roi_report_csv

    sites = list(db.execute(select(Site).where(Site.workspace_id == client_workspace_id)).scalars())
    if not sites:
        raise api_error(404, "no_sites", "This client workspace has no registered sites.")
    today = date.today()
    csv_text = build_roi_report_csv(db, site=sites[0], period_start=today - timedelta(days=28), period_end=today)
    return Response(content=csv_text, media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=client-report-{client_workspace_id}.csv"})
