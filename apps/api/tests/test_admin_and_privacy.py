"""Phase 12.5/12.6: platform admin access control and privacy workflows.

Route handlers are called directly with hand-built Principal/
WorkspaceContext objects - the session-cookie/CSRF HTTP layer they sit
behind is already covered by test_auth.py and test_workspaces.py; what's
novel here is the is_platform_admin gate and the privacy data flows.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from rankseo.api import admin, privacy
from rankseo.deps import Principal, WorkspaceContext, require_platform_admin
from rankseo.models import AccountDeletionRequest, Membership, Site, User, Workspace


def _user(session, *, is_platform_admin: bool) -> User:
    unique = uuid.uuid4().hex[:8]
    user = User(email=f"user-{unique}@example.test", email_normalised=f"user-{unique}@example.test", password_hash="x", is_platform_admin=is_platform_admin)
    session.add(user)
    session.flush()
    return user


def _workspace_context(session, *, owner_is_admin: bool = False) -> WorkspaceContext:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Admin fixture", slug=f"admin-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    session.add(Site(workspace_id=workspace.id, name="Site", origin="https://example.com", url_prefix="https://example.com/", property_key=f"https://example.com/{unique}/", is_verified=True, authorisation_confirmed=True))
    session.flush()
    user = _user(session, is_platform_admin=owner_is_admin)
    principal = Principal(user=user, session=None)
    return WorkspaceContext(workspace=workspace, role="owner", principal=principal)


def test_require_platform_admin_rejects_regular_user(session):
    user = _user(session, is_platform_admin=False)
    principal = Principal(user=user, session=None)
    with pytest.raises(Exception) as exc_info:
        require_platform_admin(principal)
    assert exc_info.value.status_code == 403


def test_require_platform_admin_accepts_admin_user(session):
    user = _user(session, is_platform_admin=True)
    principal = Principal(user=user, session=None)
    assert require_platform_admin(principal).user.id == user.id


def test_admin_list_workspaces_includes_fixture(session):
    context = _workspace_context(session)
    admin_user = _user(session, is_platform_admin=True)
    admin_principal = Principal(user=admin_user, session=None)

    rows = admin.list_workspaces(admin_principal, session)
    assert any(row.id == context.workspace.id for row in rows)


def test_admin_suspend_and_unsuspend_workspace(session):
    context = _workspace_context(session)
    admin_user = _user(session, is_platform_admin=True)
    admin_principal = Principal(user=admin_user, session=None)

    result = admin.suspend_workspace(context.workspace.id, admin.SuspendRequest(reason="non-payment"), admin_principal, session)
    assert result == {"suspended": True}
    session.refresh(context.workspace)
    assert context.workspace.suspended_at is not None
    assert context.workspace.suspended_reason == "non-payment"

    admin.unsuspend_workspace(context.workspace.id, admin_principal, session)
    session.refresh(context.workspace)
    assert context.workspace.suspended_at is None


def test_admin_suspend_unknown_workspace_404s(session):
    admin_user = _user(session, is_platform_admin=True)
    admin_principal = Principal(user=admin_user, session=None)
    with pytest.raises(Exception) as exc_info:
        admin.suspend_workspace("does-not-exist", admin.SuspendRequest(reason="x"), admin_principal, session)
    assert exc_info.value.status_code == 404


def test_system_health_counts_are_non_negative(session):
    admin_user = _user(session, is_platform_admin=True)
    admin_principal = Principal(user=admin_user, session=None)
    health = admin.system_health(admin_principal, session)
    assert health.total_workspaces >= 0
    assert health.jobs_queued >= 0


def test_suspended_workspace_is_actually_blocked_from_use(session):
    """A platform-admin suspend action must stop real use of the product,
    not just flip a flag nothing reads - suspend_workspace only sets
    Workspace.suspended_at; the enforcement is resolve_workspace/
    resolve_site rejecting any further request for that workspace."""
    from rankseo.deps import resolve_site, resolve_workspace

    context = _workspace_context(session)
    admin_user = _user(session, is_platform_admin=True)
    admin_principal = Principal(user=admin_user, session=None)
    member = Membership(workspace_id=context.workspace.id, user_id=context.principal.user.id, role="owner")
    session.add(member)
    session.flush()
    site = session.execute(select(Site).where(Site.workspace_id == context.workspace.id)).scalar_one()

    # Before suspension, the member can resolve the workspace and its site.
    resolve_workspace(session, context.principal, context.workspace.id)
    resolve_site(session, context.principal, site.id)

    admin.suspend_workspace(context.workspace.id, admin.SuspendRequest(reason="non-payment"), admin_principal, session)

    with pytest.raises(Exception) as workspace_exc:
        resolve_workspace(session, context.principal, context.workspace.id)
    assert workspace_exc.value.status_code == 403
    assert workspace_exc.value.detail["error"]["code"] == "workspace_suspended"

    with pytest.raises(Exception) as site_exc:
        resolve_site(session, context.principal, site.id)
    assert site_exc.value.status_code == 403
    assert site_exc.value.detail["error"]["code"] == "workspace_suspended"

    admin.unsuspend_workspace(context.workspace.id, admin_principal, session)
    resolve_workspace(session, context.principal, context.workspace.id)
    resolve_site(session, context.principal, site.id)


def test_admin_suspend_route_requires_csrf_header_over_http(owner, workspace_a):
    """The first registered owner is the bootstrap platform admin
    (rankseo/api/auth.py). The three mutating /admin routes must enforce
    CSRF the same way every other mutating route in this codebase does -
    confirmed here over the real HTTP/dependency-injection layer, since
    a direct function call (as the rest of this file uses) bypasses that
    layer entirely and would never catch a missing CSRF dependency."""
    no_csrf = owner.raw_post(f"/api/v1/admin/workspaces/{workspace_a}/suspend", json={"reason": "test"})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "csrf_token_missing"

    with_csrf = owner.post(f"/api/v1/admin/workspaces/{workspace_a}/suspend", json={"reason": "test"})
    assert with_csrf.status_code == 200
    assert with_csrf.json() == {"suspended": True}

    owner.post(f"/api/v1/admin/workspaces/{workspace_a}/unsuspend")


def test_privacy_export_is_scoped_to_the_requesting_workspace(session):
    context_a = _workspace_context(session)
    context_b = _workspace_context(session)

    export_a = privacy.export_workspace_data(context_a, session)
    assert export_a.workspace["id"] == context_a.workspace.id
    assert all(site["id"] != "" for site in export_a.sites)
    assert export_a.workspace["id"] != context_b.workspace.id


def test_privacy_deletion_request_then_cancel(session):
    context = _workspace_context(session)

    result = privacy.request_workspace_deletion(privacy.DeletionRequestIn(reason="closing account"), context, session)
    assert result.status == "pending"

    stored = session.execute(select(AccountDeletionRequest).where(AccountDeletionRequest.workspace_id == context.workspace.id)).scalar_one()
    assert stored.status == "pending"
    assert stored.scheduled_for > stored.created_at

    cancel_result = privacy.cancel_workspace_deletion(context, session)
    assert cancel_result == {"cancelled": True}
    session.refresh(stored)
    assert stored.status == "cancelled"


def test_privacy_deletion_request_is_idempotent_while_pending(session):
    context = _workspace_context(session)
    first = privacy.request_workspace_deletion(privacy.DeletionRequestIn(reason=None), context, session)
    second = privacy.request_workspace_deletion(privacy.DeletionRequestIn(reason=None), context, session)
    assert first.id == second.id


def test_privacy_cancel_without_pending_request_errors(session):
    context = _workspace_context(session)
    with pytest.raises(Exception) as exc_info:
        privacy.cancel_workspace_deletion(context, session)
    assert exc_info.value.status_code == 404
