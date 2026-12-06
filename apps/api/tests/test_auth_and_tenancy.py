"""Authentication, CSRF, roles and cross-tenant isolation.

The isolation tests are the important ones: they assert that a valid session in
tenant A cannot read or write tenant B's resources by id, and that the API does
not even confirm those ids exist.
"""

from __future__ import annotations

import pytest

from .conftest import OWNER_PASSWORD, ApiUser, make_member, register_site


# ------------------------------------------------------------------- bootstrap
def test_bootstrap_state_before_and_after_first_owner(client):
    assert client.get("/api/v1/auth/bootstrap-state").json() == {"needs_first_owner": True}
    response = client.post(
        "/api/v1/auth/register-owner",
        json={
            "email": "first@example.test",
            "password": OWNER_PASSWORD,
            "workspace_name": "First",
        },
    )
    assert response.status_code == 201
    assert client.get("/api/v1/auth/bootstrap-state").json() == {"needs_first_owner": False}


def test_bootstrap_closes_after_the_first_owner(owner, client):
    response = client.post(
        "/api/v1/auth/register-owner",
        json={"email": "second@example.test", "password": OWNER_PASSWORD, "workspace_name": "Second"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "bootstrap_closed"


def test_no_shared_default_admin_password_exists(client):
    """A fresh install must have no account at all until one is created."""
    for candidate in ("admin", "admin@admin.com", "admin@example.com", "root@localhost"):
        response = client.post(
            "/api/v1/auth/login", json={"email": candidate, "password": "admin"}
        )
        assert response.status_code == 401


def test_weak_bootstrap_password_rejected(client):
    response = client.post(
        "/api/v1/auth/register-owner",
        json={"email": "weak@example.test", "password": "alllowercase", "workspace_name": "W"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] in ("weak_password", "validation_error")


# ----------------------------------------------------------------- session
def test_session_cookie_is_httponly_and_lax(owner, client):
    client.cookies.clear()
    response = client.post(
        "/api/v1/auth/login", json={"email": owner.email, "password": owner.password}
    )
    joined = " ".join(
        value for key, value in response.headers.multi_items() if key.lower() == "set-cookie"
    )
    assert "rankseo_session" in joined
    assert "HttpOnly" in joined
    assert "samesite=lax" in joined.lower()
    # The CSRF cookie is deliberately readable by the SPA (double-submit pattern).
    csrf_cookie = next(
        value
        for key, value in response.headers.multi_items()
        if key.lower() == "set-cookie" and value.startswith("rankseo_csrf=")
    )
    assert "HttpOnly" not in csrf_cookie


def test_session_response_never_contains_the_password_hash(owner):
    body = owner.get("/api/v1/auth/session").text
    assert "argon2" not in body
    assert "password" not in body.lower()


def test_unauthenticated_requests_are_rejected(client):
    client.cookies.clear()
    for url in (
        "/api/v1/workspaces",
        "/api/v1/sites",
        "/api/v1/auth/session",
    ):
        response = client.get(url)
        assert response.status_code == 401, url
        assert response.json()["error"]["code"] == "not_authenticated"


def test_invalid_session_cookie_is_rejected(client):
    client.cookies.clear()
    client.cookies.set("rankseo_session", "not-a-real-token")
    assert client.get("/api/v1/workspaces").status_code == 401


def test_logout_revokes_the_session(owner):
    assert owner.post("/api/v1/auth/logout").status_code == 204
    assert owner.get("/api/v1/workspaces").status_code == 401


def test_password_change_revokes_all_sessions(owner, client):
    response = owner.post(
        "/api/v1/auth/change-password",
        json={"current_password": OWNER_PASSWORD, "new_password": "BrandNewPass!2026"},
    )
    assert response.status_code == 204
    assert owner.get("/api/v1/workspaces").status_code == 401
    client.cookies.clear()
    assert (
        client.post(
            "/api/v1/auth/login", json={"email": owner.email, "password": "BrandNewPass!2026"}
        ).status_code
        == 200
    )


def test_password_change_requires_the_current_password(owner):
    response = owner.post(
        "/api/v1/auth/change-password",
        json={"current_password": "wrong-one-entirely", "new_password": "BrandNewPass!2026"},
    )
    assert response.status_code == 403


def test_login_rate_limit_locks_out_repeated_failures(owner, client):
    client.cookies.clear()
    statuses = [
        client.post(
            "/api/v1/auth/login", json={"email": owner.email, "password": f"wrong-{i}"}
        ).status_code
        for i in range(12)
    ]
    assert 429 in statuses, "repeated failures must be rate limited"
    assert statuses.index(429) >= 5, "the limit must not trip on a couple of typos"


# -------------------------------------------------------------------- CSRF
def test_state_changing_request_without_csrf_header_is_refused(owner):
    response = owner.raw_post("/api/v1/workspaces", json={"name": "No CSRF", "kind": "live"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_token_missing"


def test_state_changing_request_with_wrong_csrf_header_is_refused(owner):
    response = owner.post(
        "/api/v1/workspaces",
        json={"name": "Bad CSRF", "kind": "live"},
        headers={"X-CSRF-Token": "forged-token"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_token_invalid"


def test_reads_do_not_require_csrf(owner):
    assert owner.get("/api/v1/workspaces").status_code == 200


# ------------------------------------------------------------------- roles
def test_viewer_cannot_create_or_modify(owner, workspace_a):
    site = register_site(owner, workspace_a)
    viewer = make_member(owner, workspace_a, "viewer@example.test", "viewer", "ViewerPass!2026x")

    assert viewer.get(f"/api/v1/sites/{site['id']}").status_code == 200

    response = viewer.post(
        f"/api/v1/workspaces/{workspace_a}/sites",
        json={"name": "Nope", "url_prefix": "https://nope.test/"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "insufficient_role"

    assert viewer.patch(f"/api/v1/sites/{site['id']}", json={"name": "Renamed"}).status_code == 403
    assert viewer.post(f"/api/v1/sites/{site['id']}/crawls", json={}).status_code == 403
    assert viewer.delete(f"/api/v1/sites/{site['id']}").status_code == 403


def test_editor_can_manage_site_data_but_not_memberships(owner, workspace_a):
    site = register_site(owner, workspace_a)
    editor = make_member(owner, workspace_a, "editor@example.test", "editor", "EditorPass!2026x")

    assert editor.patch(f"/api/v1/sites/{site['id']}", json={"name": "Editor renamed"}).status_code == 200
    assert (
        editor.put(
            f"/api/v1/sites/{site['id']}/business-profile",
            json={"business_name": "Editor Co", "served_services": ["widgets"]},
        ).status_code
        == 200
    )

    response = editor.post(
        f"/api/v1/workspaces/{workspace_a}/members",
        json={"email": "another@example.test", "role": "viewer", "initial_password": "AnotherPass!26x"},
    )
    assert response.status_code == 403
    assert editor.delete(f"/api/v1/sites/{site['id']}").status_code == 403


def test_only_an_owner_may_confirm_authorisation(owner, workspace_a):
    site = register_site(owner, workspace_a, authorisation_confirmed=False)
    editor = make_member(owner, workspace_a, "editor2@example.test", "editor", "EditorPass!2026x")
    assert (
        editor.patch(
            f"/api/v1/sites/{site['id']}", json={"authorisation_confirmed": True}
        ).status_code
        == 403
    )
    assert (
        owner.patch(
            f"/api/v1/sites/{site['id']}", json={"authorisation_confirmed": True}
        ).status_code
        == 200
    )


def test_workspace_must_keep_an_owner(owner, workspace_a):
    members = owner.get(f"/api/v1/workspaces/{workspace_a}/members").json()
    owner_membership = next(m for m in members if m["role"] == "owner")
    response = owner.patch(
        f"/api/v1/workspaces/{workspace_a}/members/{owner_membership['id']}", json={"role": "viewer"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_owner"
    assert (
        owner.delete(
            f"/api/v1/workspaces/{workspace_a}/members/{owner_membership['id']}"
        ).status_code
        == 409
    )


def test_removing_a_member_revokes_their_sessions(owner, workspace_a):
    member = make_member(owner, workspace_a, "temp@example.test", "editor", "TempPass!2026x")
    assert member.get("/api/v1/workspaces").status_code == 200
    members = owner.get(f"/api/v1/workspaces/{workspace_a}/members").json()
    membership = next(m for m in members if m["user_email"] == "temp@example.test")
    assert owner.delete(f"/api/v1/workspaces/{workspace_a}/members/{membership['id']}").status_code == 204
    assert member.get("/api/v1/workspaces").status_code == 401


def test_generated_initial_password_is_returned_once_only(owner, workspace_a):
    response = owner.post(
        f"/api/v1/workspaces/{workspace_a}/members",
        json={"email": "generated@example.test", "role": "viewer"},
    )
    assert response.status_code == 201
    generated = response.json().get("initial_password")
    assert generated, "a generated password must be surfaced once so the owner can share it"
    listed = owner.get(f"/api/v1/workspaces/{workspace_a}/members").json()
    assert all(m.get("initial_password") is None for m in listed)
    assert ApiUser(owner.client, "generated@example.test", generated).login()


# --------------------------------------------------- cross-tenant isolation
@pytest.fixture()
def two_tenants(owner, workspace_a, client):
    """Owner A with workspace A, and a separate owner B with workspace B."""
    user_b = make_member(owner, workspace_a, "b-owner@example.test", "viewer", "BOwnerPass!2026x")
    # Give B its own workspace, then strip its membership of A so the tenants are disjoint.
    response = user_b.post("/api/v1/workspaces", json={"name": "Tenant B", "kind": "live"})
    assert response.status_code == 201
    workspace_b = response.json()["id"]
    members = owner.get(f"/api/v1/workspaces/{workspace_a}/members").json()
    membership = next(m for m in members if m["user_email"] == "b-owner@example.test")
    owner.delete(f"/api/v1/workspaces/{workspace_a}/members/{membership['id']}")
    user_b.login()

    site_a = register_site(owner, workspace_a, name="Site A", url_prefix="https://tenant-a.test/")
    site_b_response = user_b.post(
        f"/api/v1/workspaces/{workspace_b}/sites",
        json={"name": "Site B", "url_prefix": "https://tenant-b.test/", "authorisation_confirmed": True},
    )
    assert site_b_response.status_code == 201
    return {
        "owner_a": owner,
        "owner_b": user_b,
        "workspace_a": workspace_a,
        "workspace_b": workspace_b,
        "site_a": site_a,
        "site_b": site_b_response.json(),
    }


def test_tenant_cannot_see_the_other_tenants_workspaces(two_tenants):
    a_workspaces = {w["id"] for w in two_tenants["owner_a"].get("/api/v1/workspaces").json()}
    b_workspaces = {w["id"] for w in two_tenants["owner_b"].get("/api/v1/workspaces").json()}
    assert two_tenants["workspace_b"] not in a_workspaces
    assert two_tenants["workspace_a"] not in b_workspaces


def test_tenant_cannot_list_the_other_tenants_sites(two_tenants):
    a_sites = {s["id"] for s in two_tenants["owner_a"].get("/api/v1/sites").json()}
    assert two_tenants["site_b"]["id"] not in a_sites


@pytest.mark.parametrize(
    "template",
    [
        "/api/v1/sites/{site_id}",
        "/api/v1/sites/{site_id}/pages",
        "/api/v1/sites/{site_id}/crawls",
        "/api/v1/sites/{site_id}/business-profile",
        "/api/v1/sites/{site_id}/overview",
        "/api/v1/sites/{site_id}/opportunities",
        "/api/v1/sites/{site_id}/clusters",
        "/api/v1/sites/{site_id}/search/analytics",
        "/api/v1/sites/{site_id}/search/coverage",
        "/api/v1/sites/{site_id}/search/imports",
        "/api/v1/sites/{site_id}/verify",
        "/api/v1/sites/{site_id}/crawl-summary",
        "/api/v1/sites/{site_id}/opportunity-runs",
        "/api/v1/sites/{site_id}/scoring-settings",
        "/api/v1/sites/{site_id}/excluded-queries",
        "/api/v1/sites/{site_id}/opportunity-summary",
    ],
)
def test_cross_tenant_site_reads_return_404_not_403(two_tenants, template):
    """A 403 would confirm the id exists; a 404 reveals nothing."""
    url = template.format(site_id=two_tenants["site_b"]["id"])
    response = two_tenants["owner_a"].get(url)
    assert response.status_code == 404, f"{url} -> {response.status_code}"
    assert response.json()["error"]["code"] == "site_not_found"


@pytest.mark.parametrize(
    "method,template,body",
    [
        ("patch", "/api/v1/sites/{site_id}", {"name": "hijacked"}),
        ("post", "/api/v1/sites/{site_id}/crawls", {}),
        ("put", "/api/v1/sites/{site_id}/business-profile", {"business_name": "Hijack"}),
        ("post", "/api/v1/sites/{site_id}/verify", {"method": "well_known"}),
        ("post", "/api/v1/sites/{site_id}/opportunity-runs", None),
        ("delete", "/api/v1/sites/{site_id}", None),
    ],
)
def test_cross_tenant_site_writes_are_refused(two_tenants, method, template, body):
    url = template.format(site_id=two_tenants["site_b"]["id"])
    caller = getattr(two_tenants["owner_a"], method)
    response = caller(url, json=body) if body is not None else caller(url)
    assert response.status_code == 404, f"{method} {url} -> {response.status_code}"


@pytest.mark.parametrize(
    "template",
    [
        "/api/v1/workspaces/{workspace_id}",
        "/api/v1/workspaces/{workspace_id}/members",
        "/api/v1/workspaces/{workspace_id}/sites",
        "/api/v1/workspaces/{workspace_id}/audit",
        "/api/v1/workspaces/{workspace_id}/jobs",
        "/api/v1/workspaces/{workspace_id}/integrations/google",
    ],
)
def test_cross_tenant_workspace_reads_return_404(two_tenants, template):
    url = template.format(workspace_id=two_tenants["workspace_b"])
    response = two_tenants["owner_a"].get(url)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "workspace_not_found"


def test_cross_tenant_membership_write_is_refused(two_tenants):
    response = two_tenants["owner_a"].post(
        f"/api/v1/workspaces/{two_tenants['workspace_b']}/members",
        json={"email": "intruder@example.test", "role": "owner", "initial_password": "Intrude!2026x"},
    )
    assert response.status_code == 404


def test_cross_tenant_job_read_is_refused(two_tenants):
    site_b = two_tenants["site_b"]["id"]
    owner_b = two_tenants["owner_b"]
    owner_b.patch(f"/api/v1/sites/{site_b}", json={"name": "Site B"})
    run = owner_b.post(f"/api/v1/sites/{site_b}/opportunity-runs")
    assert run.status_code == 202
    job_id = run.json()["job_id"]
    assert owner_b.get(f"/api/v1/jobs/{job_id}").status_code == 200
    assert two_tenants["owner_a"].get(f"/api/v1/jobs/{job_id}").status_code == 404
    assert two_tenants["owner_a"].post(f"/api/v1/jobs/{job_id}/cancel").status_code == 404


def test_audit_log_is_scoped_to_the_workspace(two_tenants):
    events_a = two_tenants["owner_a"].get(
        f"/api/v1/workspaces/{two_tenants['workspace_a']}/audit"
    ).json()
    assert events_a["items"]
    assert all(e["workspace_id"] == two_tenants["workspace_a"] for e in events_a["items"])
    assert not any("tenant-b.test" in (e.get("summary") or "") for e in events_a["items"])


def test_a_nonexistent_id_also_returns_404(two_tenants):
    response = two_tenants["owner_a"].get("/api/v1/sites/" + "0" * 32)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "site_not_found"
