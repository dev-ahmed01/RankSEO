"""Authentication, CSRF and tenancy dependencies.

Authorisation model
-------------------
Every tenant-scoped route resolves its resources through
:func:`require_site` / :func:`require_workspace`, which filter by the caller's
membership **in the SQL query itself**. An id belonging to another tenant
therefore returns 404 rather than 403, so the API never confirms that a
resource exists in a workspace the caller cannot see.

Roles: ``viewer`` read-only, ``editor`` manages authorised site data,
``owner`` additionally manages memberships and credentials.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Callable

if TYPE_CHECKING:
    from .models import ConnectorCredential, ConnectorInstallation

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db, utcnow
from .models import (
    ROLE_EDITOR,
    ROLE_OWNER,
    ROLE_RANK,
    ROLE_VIEWER,
    Membership,
    Site,
    User,
    UserSession,
    Workspace,
)
from .security import constant_time_equals, hash_token

log = logging.getLogger(__name__)

SessionDep = Annotated[Session, Depends(get_db)]
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def api_error(
    status_code: int, code: str, message: str, *, field: str | None = None, hint: str | None = None
) -> HTTPException:
    payload = {"error": {"code": code, "message": message}}
    if field:
        payload["error"]["field"] = field
    if hint:
        payload["error"]["hint"] = hint
    return HTTPException(status_code=status_code, detail=payload)


@dataclass(slots=True)
class Principal:
    user: User
    session: UserSession

    @property
    def id(self) -> str:
        return self.user.id


def _load_session(db: Session, token: str | None) -> UserSession | None:
    if not token:
        return None
    record = db.execute(
        select(UserSession).where(UserSession.token_hash == hash_token(token))
    ).scalar_one_or_none()
    if record is None:
        return None
    now = utcnow()
    if record.revoked_at is not None or record.expires_at <= now:
        return None
    settings = get_settings()
    idle_limit = timedelta(minutes=settings.session_idle_timeout_minutes)
    if record.last_seen_at and now - record.last_seen_at > idle_limit:
        record.revoked_at = now
        db.commit()
        return None
    return record


def get_principal(
    request: Request,
    db: SessionDep,
    session_cookie: Annotated[str | None, Cookie(alias="rankseo_session")] = None,
) -> Principal:
    record = _load_session(db, session_cookie)
    if record is None:
        raise api_error(
            status.HTTP_401_UNAUTHORIZED, "not_authenticated", "Sign in to continue."
        )
    user = db.get(User, record.user_id)
    if user is None or not user.is_active:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "account_inactive", "This account is not active.")
    record.last_seen_at = utcnow()
    db.commit()
    request.state.principal_id = user.id
    request.state.session_id = record.id
    return Principal(user=user, session=record)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def enforce_csrf(
    request: Request,
    principal: PrincipalDep,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> Principal:
    """Double-submit CSRF: the header must match the session's stored hash."""
    if request.method not in UNSAFE_METHODS:
        return principal
    if not csrf_header:
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "csrf_token_missing",
            "This request needs an X-CSRF-Token header.",
            hint="Read the token from GET /api/v1/auth/session.",
        )
    if not constant_time_equals(hash_token(csrf_header), principal.session.csrf_token_hash):
        raise api_error(status.HTTP_403_FORBIDDEN, "csrf_token_invalid", "CSRF token did not match.")
    return principal


CsrfPrincipalDep = Annotated[Principal, Depends(enforce_csrf)]


# ----------------------------------------------------------------- tenancy
@dataclass(slots=True)
class WorkspaceContext:
    workspace: Workspace
    role: str
    principal: Principal

    @property
    def id(self) -> str:
        return self.workspace.id

    @property
    def is_demo(self) -> bool:
        return self.workspace.kind == "demo"

    def at_least(self, role: str) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK.get(role, 99)

    def require(self, role: str) -> None:
        if not self.at_least(role):
            raise api_error(
                status.HTTP_403_FORBIDDEN,
                "insufficient_role",
                f"This action needs the '{role}' role; you have '{self.role}'.",
            )


def memberships_for(db: Session, user: User) -> list[tuple[Workspace, str, int]]:
    rows = db.execute(
        select(Workspace, Membership.role, func.count(Site.id))
        .join(Membership, Membership.workspace_id == Workspace.id)
        .outerjoin(Site, (Site.workspace_id == Workspace.id) & (Site.archived_at.is_(None)))
        .where(Membership.user_id == user.id)
        .group_by(Workspace.id, Membership.role)
        .order_by(Workspace.kind.desc(), Workspace.name.asc())
    ).all()
    return [(workspace, role, int(count or 0)) for workspace, role, count in rows]


def _reject_if_suspended(workspace: Workspace) -> None:
    """A platform admin's suspend action (Phase 12.5) must actually stop
    use of the product, not just flip a flag nothing reads - enforced
    here, the one chokepoint every workspace- and site-scoped request
    resolves through, rather than at each individual route."""
    if workspace.suspended_at is not None:
        raise api_error(
            status.HTTP_403_FORBIDDEN, "workspace_suspended",
            f"This workspace has been suspended: {workspace.suspended_reason or 'no reason given'}. Contact support.",
        )


def resolve_workspace(db: Session, principal: Principal, workspace_id: str) -> WorkspaceContext:
    row = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Workspace.id == workspace_id, Membership.user_id == principal.user.id)
    ).first()
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "workspace_not_found", "Workspace not found.")
    workspace, role = row
    _reject_if_suspended(workspace)
    return WorkspaceContext(workspace=workspace, role=role, principal=principal)


def require_workspace(
    workspace_id: str, db: SessionDep, principal: PrincipalDep
) -> WorkspaceContext:
    return resolve_workspace(db, principal, workspace_id)


WorkspaceDep = Annotated[WorkspaceContext, Depends(require_workspace)]


def require_workspace_csrf(
    workspace_id: str, db: SessionDep, principal: CsrfPrincipalDep
) -> WorkspaceContext:
    return resolve_workspace(db, principal, workspace_id)


WorkspaceCsrfDep = Annotated[WorkspaceContext, Depends(require_workspace_csrf)]


@dataclass(slots=True)
class SiteContext:
    site: Site
    workspace: WorkspaceContext

    @property
    def id(self) -> str:
        return self.site.id

    @property
    def workspace_id(self) -> str:
        return self.site.workspace_id

    def require(self, role: str) -> None:
        self.workspace.require(role)

    def require_verified(self) -> None:
        if not self.site.is_verified:
            raise api_error(
                status.HTTP_409_CONFLICT,
                "site_not_verified",
                "Verify ownership of this site before running live crawls or imports.",
                hint="POST /api/v1/sites/{site_id}/verify to start verification.",
            )
        if not self.site.authorisation_confirmed:
            raise api_error(
                status.HTTP_409_CONFLICT,
                "authorisation_not_confirmed",
                "An owner must confirm authorisation to analyse this site.",
            )


def resolve_site(db: Session, principal: Principal, site_id: str) -> SiteContext:
    """Load a site *through* the caller's membership, so cross-tenant ids 404."""
    row = db.execute(
        select(Site, Workspace, Membership.role)
        .join(Workspace, Workspace.id == Site.workspace_id)
        .join(Membership, Membership.workspace_id == Site.workspace_id)
        .where(Site.id == site_id, Membership.user_id == principal.user.id)
    ).first()
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "site_not_found", "Site not found.")
    site, workspace, role = row
    _reject_if_suspended(workspace)
    return SiteContext(
        site=site,
        workspace=WorkspaceContext(workspace=workspace, role=role, principal=principal),
    )


def require_site(site_id: str, db: SessionDep, principal: PrincipalDep) -> SiteContext:
    return resolve_site(db, principal, site_id)


SiteDep = Annotated[SiteContext, Depends(require_site)]


def require_site_csrf(site_id: str, db: SessionDep, principal: CsrfPrincipalDep) -> SiteContext:
    return resolve_site(db, principal, site_id)


SiteCsrfDep = Annotated[SiteContext, Depends(require_site_csrf)]


def role_guard(role: str) -> Callable[[SiteContext], SiteContext]:
    def dependency(context: SiteCsrfDep) -> SiteContext:
        context.require(role)
        return context

    return dependency


SiteEditorDep = Annotated[SiteContext, Depends(role_guard(ROLE_EDITOR))]
SiteOwnerDep = Annotated[SiteContext, Depends(role_guard(ROLE_OWNER))]


def workspace_role_guard(role: str) -> Callable[[WorkspaceContext], WorkspaceContext]:
    def dependency(context: WorkspaceCsrfDep) -> WorkspaceContext:
        context.require(role)
        return context

    return dependency


WorkspaceEditorDep = Annotated[WorkspaceContext, Depends(workspace_role_guard(ROLE_EDITOR))]
WorkspaceOwnerDep = Annotated[WorkspaceContext, Depends(workspace_role_guard(ROLE_OWNER))]


def require_platform_admin(principal: PrincipalDep) -> Principal:
    """Phase 12.5: reuses User.is_platform_admin (already part of the
    Phase 1 schema) rather than inventing a second admin flag. This is
    deliberately independent of workspace membership - a platform
    admin's access is to RankSEO's own operational data, never a
    bypass of tenant isolation on a specific workspace's content."""
    if not principal.user.is_platform_admin:
        raise api_error(status.HTTP_403_FORBIDDEN, "platform_admin_required", "This action requires platform administrator access.")
    return principal


PlatformAdminDep = Annotated[Principal, Depends(require_platform_admin)]


def require_platform_admin_csrf(principal: CsrfPrincipalDep) -> Principal:
    """Same gate as require_platform_admin, but for state-changing admin
    routes (suspend/unsuspend a workspace, resolve an alert) - every
    other mutating dependency in this module (WorkspaceCsrfDep,
    SiteCsrfDep) requires a matching X-CSRF-Token header via
    CsrfPrincipalDep; the platform-admin surface had been the one
    inconsistent exception, depending on the non-CSRF PrincipalDep."""
    if not principal.user.is_platform_admin:
        raise api_error(status.HTTP_403_FORBIDDEN, "platform_admin_required", "This action requires platform administrator access.")
    return principal


PlatformAdminCsrfDep = Annotated[Principal, Depends(require_platform_admin_csrf)]


# ------------------------------------------------------------------ paging
@dataclass(slots=True)
class Pagination:
    limit: int
    offset: int
    sort: str | None
    order: str

    def apply(self, stmt, sortable: dict[str, object], default: str):
        column = sortable.get(self.sort or default) or sortable[default]
        ordered = column.desc() if self.order == "desc" else column.asc()
        return stmt.order_by(ordered).limit(self.limit).offset(self.offset)


def pagination(
    limit: int = 50, offset: int = 0, sort: str | None = None, order: str = "desc"
) -> Pagination:
    if limit < 1 or limit > 500:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_limit", "limit must be between 1 and 500."
        )
    if offset < 0 or offset > 1_000_000:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_offset", "offset must be between 0 and 1,000,000."
        )
    if order not in ("asc", "desc"):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_order", "order must be 'asc' or 'desc'."
        )
    return Pagination(limit=limit, offset=offset, sort=sort, order=order)


PaginationDep = Annotated[Pagination, Depends(pagination)]


def validated_sort(pagination: Pagination, allowed: dict[str, object], default: str) -> str:
    """Reject an unknown sort field instead of silently ignoring it."""
    if pagination.sort and pagination.sort not in allowed:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "invalid_sort",
            f"sort must be one of: {', '.join(sorted(allowed))}.",
            field="sort",
        )
    return pagination.sort or default


ROLE_LABELS = {ROLE_OWNER: "Owner", ROLE_EDITOR: "Editor", ROLE_VIEWER: "Viewer"}


# ============================================================================
# Phase 5: connector authentication
#
# The site a connector request applies to is resolved *from the credential
# itself*, never from a client-supplied path/query parameter. This is a
# structural guarantee, not a check that could be forgotten on one route:
# every connector endpoint takes no site_id at all, so there is nothing for a
# caller to even try substituting another tenant's id into.
# ============================================================================
@dataclass(slots=True)
class ConnectorPrincipal:
    credential: "ConnectorCredential"
    installation: "ConnectorInstallation"
    site: Site

    @property
    def workspace_id(self) -> str:
        return self.site.workspace_id


def _connector_credential_scope(required_scope: str):
    def dependency(request: Request, db: SessionDep) -> ConnectorPrincipal:
        from .models import ConnectorCredential, ConnectorInstallation

        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            raise api_error(
                status.HTTP_401_UNAUTHORIZED, "connector_token_missing",
                "Provide the connector credential as 'Authorization: Bearer <token>'.",
            )
        token = header[7:].strip()
        if not token:
            raise api_error(status.HTTP_401_UNAUTHORIZED, "connector_token_missing", "Empty bearer token.")

        row = db.execute(
            select(ConnectorCredential).where(ConnectorCredential.token_hash == hash_token(token))
        ).scalar_one_or_none()
        if row is None:
            raise api_error(status.HTTP_401_UNAUTHORIZED, "connector_token_invalid", "Unknown connector credential.")
        now = utcnow()
        if row.revoked_at is not None:
            raise api_error(status.HTTP_401_UNAUTHORIZED, "connector_token_revoked", "This credential has been revoked.")
        if row.expires_at is not None and row.expires_at <= now:
            raise api_error(status.HTTP_401_UNAUTHORIZED, "connector_token_expired", "This credential has expired.")
        if required_scope not in (row.scopes or []):
            raise api_error(
                status.HTTP_403_FORBIDDEN, "connector_scope_missing",
                f"This credential does not have the '{required_scope}' scope.",
            )

        installation = db.execute(
            select(ConnectorInstallation).where(ConnectorInstallation.site_id == row.site_id)
        ).scalar_one_or_none()
        if installation is None or installation.status == "disabled":
            raise api_error(status.HTTP_409_CONFLICT, "connector_disabled", "The connector for this site is disabled.")
        site = db.get(Site, row.site_id)
        if site is None or site.archived_at is not None:
            raise api_error(status.HTTP_404_NOT_FOUND, "site_not_found", "The site for this credential no longer exists.")

        row.last_used_at = now
        db.commit()
        return ConnectorPrincipal(credential=row, installation=installation, site=site)

    return dependency


ConnectorManifestReadDep = Annotated[ConnectorPrincipal, Depends(_connector_credential_scope("manifest_read"))]
ConnectorHeartbeatDep = Annotated[ConnectorPrincipal, Depends(_connector_credential_scope("heartbeat_write"))]
ConnectorAckDep = Annotated[ConnectorPrincipal, Depends(_connector_credential_scope("ack_write"))]
