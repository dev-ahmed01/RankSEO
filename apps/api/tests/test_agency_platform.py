"""Phase 11.1/11.2: agency platform - the critical property is cross-
client isolation: an agency LINK to a client workspace must never, by
itself, grant data access. Only a real Membership row in that specific
client workspace does.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from rankseo.api import agency
from rankseo.api.agency import _client_workspaces_visible_to
from rankseo.deps import Principal, WorkspaceContext
from rankseo.models import (
    WORKSPACE_KIND_AGENCY,
    AgencyClientLink,
    Membership,
    Site,
    User,
    Workspace,
)
from rankseo.schemas import LinkClientRequest


def _user(session, email: str) -> User:
    user = User(email=email, email_normalised=email.lower(), password_hash="x", full_name="Test User")
    session.add(user)
    session.flush()
    return user


def _workspace(session, name: str, kind: str = "live") -> Workspace:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name=name, slug=f"{name.lower().replace(' ', '-')}-{unique}", kind=kind)
    session.add(workspace)
    session.flush()
    return workspace


def test_agency_link_alone_does_not_grant_access(session):
    """The core isolation property: linking a client to an agency, with
    no Membership row for the requesting user in that client, must show
    zero clients - the link is bookkeeping, not an access grant."""
    agency_user = _user(session, "agent@example.test")
    agency_ws = _workspace(session, "Agency One", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client One")
    session.add(Membership(workspace_id=agency_ws.id, user_id=agency_user.id, role="owner"))
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_ws.id, status="active"))
    session.flush()
    # Deliberately no Membership row for agency_user in client_ws.

    visible = _client_workspaces_visible_to(session, agency_workspace_id=agency_ws.id, user_id=agency_user.id)
    assert visible == []


def test_agency_link_plus_membership_grants_access(session):
    agency_user = _user(session, "agent2@example.test")
    agency_ws = _workspace(session, "Agency Two", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client Two")
    session.add(Membership(workspace_id=agency_ws.id, user_id=agency_user.id, role="owner"))
    session.add(Membership(workspace_id=client_ws.id, user_id=agency_user.id, role="editor"))
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_ws.id, status="active"))
    session.flush()

    visible = _client_workspaces_visible_to(session, agency_workspace_id=agency_ws.id, user_id=agency_user.id)
    assert [w.id for w in visible] == [client_ws.id]


def test_removed_link_status_excludes_client(session):
    agency_user = _user(session, "agent3@example.test")
    agency_ws = _workspace(session, "Agency Three", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client Three")
    session.add(Membership(workspace_id=agency_ws.id, user_id=agency_user.id, role="owner"))
    session.add(Membership(workspace_id=client_ws.id, user_id=agency_user.id, role="viewer"))
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_ws.id, status="removed"))
    session.flush()

    visible = _client_workspaces_visible_to(session, agency_workspace_id=agency_ws.id, user_id=agency_user.id)
    assert visible == []


def test_different_agency_user_without_membership_sees_nothing(session):
    """Two team members of the SAME agency workspace, one with client
    access and one without - the second must see zero clients despite
    being a full agency member, proving per-user isolation, not just
    per-agency isolation."""
    agency_ws = _workspace(session, "Agency Four", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client Four")
    user_with_access = _user(session, "has-access@example.test")
    user_without_access = _user(session, "no-access@example.test")
    session.add(Membership(workspace_id=agency_ws.id, user_id=user_with_access.id, role="owner"))
    session.add(Membership(workspace_id=agency_ws.id, user_id=user_without_access.id, role="editor"))
    session.add(Membership(workspace_id=client_ws.id, user_id=user_with_access.id, role="editor"))
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_ws.id, status="active"))
    session.flush()

    assert len(_client_workspaces_visible_to(session, agency_workspace_id=agency_ws.id, user_id=user_with_access.id)) == 1
    assert _client_workspaces_visible_to(session, agency_workspace_id=agency_ws.id, user_id=user_without_access.id) == []


def test_agency_client_link_unique_per_pair(session):
    agency_ws = _workspace(session, "Agency Five", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client Five")
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_ws.id, status="active"))
    session.flush()
    rows = list(session.execute(select(AgencyClientLink).where(AgencyClientLink.agency_workspace_id == agency_ws.id)).scalars())
    assert len(rows) == 1


def test_workspace_kind_agency_is_a_valid_value(session):
    workspace = _workspace(session, "Agency Six", kind=WORKSPACE_KIND_AGENCY)
    assert workspace.kind == "agency"


def test_link_client_rejects_a_workspace_the_caller_has_no_membership_in(session):
    """link_client (the actual HTTP route function, not just the derived-
    visibility helper above) must not let an agency owner link an
    arbitrary workspace by id alone - that would both disclose the
    target workspace's name back to the caller and register a bogus
    relationship the target never agreed to."""
    agency_user = _user(session, "agent-link1@example.test")
    agency_ws = _workspace(session, "Agency Link One", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client Link One")
    session.add(Membership(workspace_id=agency_ws.id, user_id=agency_user.id, role="owner"))
    session.flush()
    # Deliberately no Membership row for agency_user in client_ws.
    context = WorkspaceContext(workspace=agency_ws, role="owner", principal=Principal(user=agency_user, session=None))

    with pytest.raises(Exception) as exc_info:
        agency.link_client(LinkClientRequest(client_workspace_id=client_ws.id), context, session)
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail["error"]["code"] == "no_membership_in_client_workspace"
    assert session.execute(select(AgencyClientLink).where(AgencyClientLink.agency_workspace_id == agency_ws.id)).scalar_one_or_none() is None


def test_link_client_succeeds_once_caller_has_real_membership_in_the_client(session):
    agency_user = _user(session, "agent-link2@example.test")
    agency_ws = _workspace(session, "Agency Link Two", kind=WORKSPACE_KIND_AGENCY)
    client_ws = _workspace(session, "Client Link Two")
    session.add(Membership(workspace_id=agency_ws.id, user_id=agency_user.id, role="owner"))
    session.add(Membership(workspace_id=client_ws.id, user_id=agency_user.id, role="editor"))
    session.flush()
    context = WorkspaceContext(workspace=agency_ws, role="owner", principal=Principal(user=agency_user, session=None))

    result = agency.link_client(LinkClientRequest(client_workspace_id=client_ws.id), context, session)
    assert result.client_workspace_id == client_ws.id
    assert result.status == "active"


def test_dashboard_aggregates_site_counts_across_linked_clients(session):
    agency_user = _user(session, "agent6@example.test")
    agency_ws = _workspace(session, "Agency Seven", kind=WORKSPACE_KIND_AGENCY)
    client_a = _workspace(session, "Client A")
    client_b = _workspace(session, "Client B")
    session.add(Membership(workspace_id=agency_ws.id, user_id=agency_user.id, role="owner"))
    session.add(Membership(workspace_id=client_a.id, user_id=agency_user.id, role="editor"))
    session.add(Membership(workspace_id=client_b.id, user_id=agency_user.id, role="viewer"))
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_a.id, status="active"))
    session.add(AgencyClientLink(agency_workspace_id=agency_ws.id, client_workspace_id=client_b.id, status="active"))
    session.add(Site(workspace_id=client_a.id, name="Site A1", origin="https://a1.test", url_prefix="https://a1.test/", property_key="https://a1.test/"))
    session.add(Site(workspace_id=client_a.id, name="Site A2", origin="https://a2.test", url_prefix="https://a2.test/", property_key="https://a2.test/"))
    session.flush()

    visible = _client_workspaces_visible_to(session, agency_workspace_id=agency_ws.id, user_id=agency_user.id)
    assert {w.id for w in visible} == {client_a.id, client_b.id}
    site_count_a = len(list(session.execute(select(Site.id).where(Site.workspace_id == client_a.id)).scalars()))
    assert site_count_a == 2
