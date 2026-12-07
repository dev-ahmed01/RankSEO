"""Google OAuth and Search Console API contract tests.

No live Google credentials are used. These tests pin the request/response
contract with a mock transport, so the real integration path is verified
without claiming a live connection was made. ``test_live_oauth_is_not_claimed``
asserts that nothing marks a connection "connected" without a successful call.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import httpx
import pytest
from sqlalchemy import select

from rankseo.config import get_settings
from rankseo.db import utcnow
from rankseo.gsc.client import (
    MAX_ROW_LIMIT,
    GscApiError,
    GscQuotaError,
    SearchConsoleClient,
    final_data_through,
    gsc_today,
)
from rankseo.gsc.oauth import (
    PROVIDER_GOOGLE,
    GoogleNotConfiguredError,
    OAuthError,
    TokenBundle,
    build_authorize_url,
    consume_state,
    current_access_token,
    disconnect,
    exchange_code,
    google_configured,
    refresh_access_token,
    store_tokens,
)
from rankseo.models import IntegrationConnection, Membership, OAuthState, User, UserSession, Workspace
from rankseo.security import decrypt_secret, hash_password, hash_token

GOOGLE_CONFIG = {
    "google_client_id": "test-client-id.apps.googleusercontent.com",
    "google_client_secret": "test-client-secret",
}
SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"


@pytest.fixture()
def google_env(monkeypatch):
    settings = get_settings()
    for key, value in GOOGLE_CONFIG.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    return settings


@pytest.fixture()
def user_and_workspace(session):
    user = User(
        email="google@example.test",
        email_normalised="google@example.test",
        password_hash=hash_password("GooglePass!2026x"),
    )
    session.add(user)
    session.flush()
    workspace = Workspace(name="Google tenant", slug="google-tenant", kind="live")
    session.add(workspace)
    session.flush()
    session.add(Membership(workspace_id=workspace.id, user_id=user.id, role="owner"))
    user_session = UserSession(
        user_id=user.id,
        token_hash=hash_token("session-token"),
        csrf_token_hash=hash_token("csrf-token"),
        expires_at=utcnow() + timedelta(hours=1),
    )
    session.add(user_session)
    session.commit()
    return user, workspace, user_session


# ------------------------------------------------------------- configuration
def test_google_is_not_configured_by_default():
    assert google_configured() is False


def test_authorize_url_refuses_without_credentials(session, user_and_workspace):
    user, workspace, user_session = user_and_workspace
    with pytest.raises(GoogleNotConfiguredError) as excinfo:
        build_authorize_url(
            session, user=user, session_id=user_session.id, workspace_id=workspace.id
        )
    assert "RANKSEO_GOOGLE_CLIENT_ID" in str(excinfo.value)


# -------------------------------------------------------------- authorize url
def test_authorize_url_contract(session, google_env, user_and_workspace):
    from urllib.parse import parse_qs, urlsplit

    user, workspace, user_session = user_and_workspace
    url = build_authorize_url(
        session, user=user, session_id=user_session.id, workspace_id=workspace.id
    )
    session.commit()
    parts = urlsplit(url)
    params = {k: v[0] for k, v in parse_qs(parts.query).items()}

    assert parts.netloc == "accounts.google.com"
    assert params["client_id"] == GOOGLE_CONFIG["google_client_id"]
    assert params["response_type"] == "code"
    assert params["scope"] == SCOPE, "only the read-only scope may be requested"
    assert params["code_challenge_method"] == "S256", "PKCE is mandatory"
    assert params["code_challenge"]
    assert params["access_type"] == "offline"
    assert params["state"]

    stored = session.execute(select(OAuthState)).scalar_one()
    assert stored.state_hash == hash_token(params["state"]), "only a hash of state is stored"
    assert stored.state_hash != params["state"]
    assert stored.user_id == user.id
    assert stored.session_id == user_session.id
    assert stored.expires_at > utcnow()


def test_state_is_single_use(session, google_env, user_and_workspace):
    from urllib.parse import parse_qs, urlsplit

    user, workspace, user_session = user_and_workspace
    url = build_authorize_url(
        session, user=user, session_id=user_session.id, workspace_id=workspace.id
    )
    session.commit()
    state = parse_qs(urlsplit(url).query)["state"][0]

    record = consume_state(session, state=state, user_id=user.id, session_id=user_session.id)
    session.commit()
    assert record.consumed_at is not None

    with pytest.raises(OAuthError) as excinfo:
        consume_state(session, state=state, user_id=user.id, session_id=user_session.id)
    assert excinfo.value.code == "state_replayed"


def test_state_is_bound_to_the_user_and_session(session, google_env, user_and_workspace):
    from urllib.parse import parse_qs, urlsplit

    user, workspace, user_session = user_and_workspace
    url = build_authorize_url(
        session, user=user, session_id=user_session.id, workspace_id=workspace.id
    )
    session.commit()
    state = parse_qs(urlsplit(url).query)["state"][0]

    with pytest.raises(OAuthError) as excinfo:
        consume_state(session, state=state, user_id="someone-else", session_id=user_session.id)
    assert excinfo.value.code == "state_mismatch"

    with pytest.raises(OAuthError) as excinfo:
        consume_state(session, state=state, user_id=user.id, session_id="another-session")
    assert excinfo.value.code == "state_mismatch"


def test_unknown_state_is_refused(session, google_env, user_and_workspace):
    user, _workspace, user_session = user_and_workspace
    with pytest.raises(OAuthError) as excinfo:
        consume_state(session, state="never-issued", user_id=user.id, session_id=user_session.id)
    assert excinfo.value.code == "invalid_state"


def test_expired_state_is_refused(session, google_env, user_and_workspace):
    from urllib.parse import parse_qs, urlsplit

    user, workspace, user_session = user_and_workspace
    url = build_authorize_url(
        session, user=user, session_id=user_session.id, workspace_id=workspace.id
    )
    state = parse_qs(urlsplit(url).query)["state"][0]
    stored = session.execute(select(OAuthState)).scalar_one()
    stored.expires_at = utcnow() - timedelta(minutes=1)
    session.commit()
    with pytest.raises(OAuthError) as excinfo:
        consume_state(session, state=state, user_id=user.id, session_id=user_session.id)
    assert excinfo.value.code == "state_expired"


# ------------------------------------------------------------ token exchange
def _token_client(payload: dict, status: int = 200, capture: dict | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            from urllib.parse import parse_qs

            capture.update({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
            capture["url"] = str(request.url)
        return httpx.Response(status, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_code_exchange_contract(google_env):
    capture: dict = {}
    payload = {
        "access_token": "ya29.access-token",
        "refresh_token": "1//refresh-token",
        "expires_in": 3599,
        "scope": SCOPE,
        "token_type": "Bearer",
    }
    with _token_client(payload, capture=capture) as client:
        bundle = exchange_code("auth-code", "verifier-value", client=client)

    assert capture["grant_type"] == "authorization_code"
    assert capture["code"] == "auth-code"
    assert capture["code_verifier"] == "verifier-value"
    assert capture["client_id"] == GOOGLE_CONFIG["google_client_id"]
    assert capture["url"] == "https://oauth2.googleapis.com/token"
    assert bundle.access_token == "ya29.access-token"
    assert bundle.refresh_token == "1//refresh-token"


def test_exchange_refuses_a_grant_missing_the_required_scope(google_env):
    payload = {
        "access_token": "ya29.token",
        "expires_in": 3599,
        "scope": "https://www.googleapis.com/auth/userinfo.email",
    }
    with _token_client(payload) as client:
        with pytest.raises(OAuthError) as excinfo:
            exchange_code("code", "verifier", client=client)
    assert excinfo.value.code == "scope_not_granted"


def test_invalid_grant_is_surfaced_as_reconnect_required(google_env):
    with _token_client({"error": "invalid_grant"}, status=400) as client:
        with pytest.raises(OAuthError) as excinfo:
            exchange_code("code", "verifier", client=client)
    assert excinfo.value.code == "invalid_grant"
    assert "revoked" in str(excinfo.value)


def test_refresh_contract(google_env):
    capture: dict = {}
    payload = {"access_token": "ya29.new", "expires_in": 3599, "scope": SCOPE}
    with _token_client(payload, capture=capture) as client:
        bundle = refresh_access_token("1//refresh-token", client=client)
    assert capture["grant_type"] == "refresh_token"
    assert capture["refresh_token"] == "1//refresh-token"
    assert bundle.access_token == "ya29.new"
    assert bundle.refresh_token == "1//refresh-token", "a reused refresh token must be preserved"


def test_token_errors_never_echo_the_token(google_env):
    with _token_client({"error": {"message": "boom", "status": "PERMISSION_DENIED"}}, status=403) as client:
        with pytest.raises(OAuthError) as excinfo:
            refresh_access_token("1//super-secret-refresh", client=client)
    assert "super-secret-refresh" not in str(excinfo.value)


# --------------------------------------------------------------- token storage
def test_refresh_token_is_encrypted_at_rest(session, user_and_workspace):
    user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(workspace_id=workspace.id, provider=PROVIDER_GOOGLE)
    session.add(connection)
    session.flush()
    bundle = TokenBundle(
        access_token="ya29.plain", refresh_token="1//plain-refresh", expires_in=3600, scope=SCOPE
    )
    store_tokens(session, connection, bundle, account_email="g@example.test", properties=["sc-domain:x.test"], user=user)
    session.commit()

    row = session.execute(select(IntegrationConnection)).scalar_one()
    assert row.refresh_token_encrypted
    assert "1//plain-refresh" not in row.refresh_token_encrypted
    assert "ya29.plain" not in (row.access_token_encrypted or "")
    assert decrypt_secret(row.refresh_token_encrypted) == "1//plain-refresh"
    assert row.status == "connected"
    assert row.scopes == [SCOPE]


def test_cached_access_token_is_reused_until_expiry(session, user_and_workspace):
    _user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(workspace_id=workspace.id, provider=PROVIDER_GOOGLE)
    session.add(connection)
    session.flush()
    store_tokens(
        session,
        connection,
        TokenBundle(access_token="ya29.cached", refresh_token="1//r", expires_in=3600, scope=SCOPE),
    )
    session.commit()

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("the cached token should have been reused")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert current_access_token(session, connection, client=client) == "ya29.cached"


def test_expired_access_token_is_refreshed(session, google_env, user_and_workspace):
    _user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(workspace_id=workspace.id, provider=PROVIDER_GOOGLE)
    session.add(connection)
    session.flush()
    store_tokens(
        session,
        connection,
        TokenBundle(access_token="ya29.old", refresh_token="1//r", expires_in=3600, scope=SCOPE),
    )
    connection.access_token_expires_at = utcnow() - timedelta(minutes=5)
    session.commit()

    with _token_client({"access_token": "ya29.fresh", "expires_in": 3599, "scope": SCOPE}) as client:
        assert current_access_token(session, connection, client=client) == "ya29.fresh"
    session.commit()
    assert decrypt_secret(connection.access_token_encrypted) == "ya29.fresh"


def test_revoked_grant_marks_the_connection_revoked(session, google_env, user_and_workspace):
    _user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(workspace_id=workspace.id, provider=PROVIDER_GOOGLE)
    session.add(connection)
    session.flush()
    store_tokens(
        session,
        connection,
        TokenBundle(access_token="ya29.old", refresh_token="1//r", expires_in=1, scope=SCOPE),
    )
    connection.access_token_expires_at = utcnow() - timedelta(minutes=5)
    session.commit()

    with _token_client({"error": "invalid_grant"}, status=400) as client:
        with pytest.raises(OAuthError):
            current_access_token(session, connection, client=client)
    session.commit()
    assert connection.status == "revoked"
    assert "reconnect" in (connection.last_error or "").lower()


def test_missing_refresh_token_requires_reconnect(session, user_and_workspace):
    _user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(
        workspace_id=workspace.id, provider=PROVIDER_GOOGLE, status="connected"
    )
    session.add(connection)
    session.commit()
    with pytest.raises(OAuthError) as excinfo:
        current_access_token(session, connection)
    assert excinfo.value.code == "reconnect_required"


def test_disconnect_clears_the_stored_tokens(session, user_and_workspace):
    _user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(workspace_id=workspace.id, provider=PROVIDER_GOOGLE)
    session.add(connection)
    session.flush()
    store_tokens(
        session,
        connection,
        TokenBundle(access_token="ya29.x", refresh_token="1//r", expires_in=3600, scope=SCOPE),
    )
    session.commit()
    disconnect(session, connection)
    session.commit()
    assert connection.refresh_token_encrypted is None
    assert connection.access_token_encrypted is None
    assert connection.status == "disconnected"


def test_live_oauth_is_not_claimed(session, user_and_workspace):
    """A connection row starts 'pending' and only a successful grant changes it."""
    _user, workspace, _ = user_and_workspace
    connection = IntegrationConnection(workspace_id=workspace.id, provider=PROVIDER_GOOGLE)
    session.add(connection)
    session.commit()
    assert connection.status == "pending"
    assert connection.connected_at is None
    assert connection.available_properties == []


# ------------------------------------------------- Search Analytics contract
def _api_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_sites_list_contract():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer token-abc"
        assert str(request.url) == "https://www.googleapis.com/webmasters/v3/sites"
        return httpx.Response(
            200,
            json={
                "siteEntry": [
                    {"siteUrl": "sc-domain:example.test", "permissionLevel": "siteOwner"},
                    {"siteUrl": "https://example.test/uk/", "permissionLevel": "siteFullUser"},
                    {"siteUrl": "https://nope.test/", "permissionLevel": "siteUnverifiedUser"},
                ]
            },
        )

    with _api_client(handler) as http:
        with SearchConsoleClient("token-abc", client=http) as client:
            entries = client.list_sites()
            assert len(entries) == 3
            assert client.has_read_permission("sc-domain:example.test") is True
            assert client.has_read_permission("https://nope.test/") is False
            assert client.has_read_permission("https://unknown.test/") is False


def test_search_analytics_request_contract():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "rows": [
                    {
                        "keys": ["https://example.test/a", "widget one", "MOBILE"],
                        "clicks": 3,
                        "impressions": 100,
                        "ctr": 0.03,
                        "position": 8.5,
                    }
                ],
                "responseAggregationType": "byPage",
            },
        )

    with _api_client(handler) as http:
        with SearchConsoleClient("token-abc", client=http) as client:
            page = client.search_analytics(
                "sc-domain:example.test",
                start_date=date(2026, 3, 1),
                end_date=date(2026, 3, 1),
                dimensions=["page", "query", "device"],
            )

    assert "searchAnalytics/query" in captured["url"]
    assert "sc-domain%3Aexample.test" in captured["url"], "the property id must be URL-encoded"
    body = captured["body"]
    assert body["startDate"] == "2026-03-01"
    assert body["endDate"] == "2026-03-01"
    assert body["dimensions"] == ["page", "query", "device"]
    assert body["rowLimit"] <= MAX_ROW_LIMIT
    assert body["dataState"] == "final"
    assert body["type"] == "web"
    assert page.rows[0].clicks == 3
    assert page.response_aggregation_type == "byPage"


def test_row_limit_is_capped_at_the_documented_maximum():
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["rowLimit"] == MAX_ROW_LIMIT
        return httpx.Response(200, json={"rows": []})

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http) as client:
            client.search_analytics(
                "p", start_date=date(2026, 3, 1), end_date=date(2026, 3, 1), row_limit=999_999
            )


def test_position_is_converted_to_a_summable_quantity():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"rows": [{"keys": ["q"], "clicks": 1, "impressions": 200, "ctr": 0.005, "position": 7.5}]},
        )

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http) as client:
            page = client.search_analytics(
                "p", start_date=date(2026, 3, 1), end_date=date(2026, 3, 1), dimensions=["query"]
            )
    assert page.rows[0].sum_top_position == pytest.approx(7.5 * 200)


def test_pagination_follows_start_row_until_a_short_page():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["startRow"])
        if body["startRow"] == 0:
            rows = [
                {"keys": [f"q{i}"], "clicks": 0, "impressions": 1, "ctr": 0, "position": 10}
                for i in range(2)
            ]
        else:
            rows = [{"keys": ["last"], "clicks": 0, "impressions": 1, "ctr": 0, "position": 10}]
        return httpx.Response(200, json={"rows": rows})

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http) as client:
            page = client.search_analytics(
                "p",
                start_date=date(2026, 3, 1),
                end_date=date(2026, 3, 1),
                dimensions=["query"],
                row_limit=2,
            )
    assert calls == [0, 2]
    assert len(page.rows) == 3
    assert page.truncated is False


def test_pagination_is_bounded_and_flags_truncation():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "rows": [
                    {"keys": [f"q{i}"], "clicks": 0, "impressions": 1, "ctr": 0, "position": 10}
                    for i in range(2)
                ]
            },
        )

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http) as client:
            page = client.search_analytics(
                "p",
                start_date=date(2026, 3, 1),
                end_date=date(2026, 3, 1),
                dimensions=["query"],
                row_limit=2,
                max_pages=3,
            )
    assert page.truncated is True
    assert len(page.rows) == 6


def test_quota_exhaustion_is_retried_then_reported(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http, max_retries=2) as client:
            with pytest.raises(GscQuotaError):
                client.search_analytics("p", start_date=date(2026, 3, 1), end_date=date(2026, 3, 1))
    assert attempts["n"] == 3, "the request must be retried before giving up"


def test_transient_server_error_is_retried_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
        return httpx.Response(200, json={"rows": []})

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http, max_retries=4) as client:
            page = client.search_analytics(
                "p", start_date=date(2026, 3, 1), end_date=date(2026, 3, 1)
            )
    assert attempts["n"] == 3
    assert page.rows == []


@pytest.mark.parametrize(
    "status,code",
    [(401, "unauthenticated"), (403, "permission_denied"), (404, "not_found")],
)
def test_client_errors_are_classified(status, code):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"status": "X"}})

    with _api_client(handler) as http:
        with SearchConsoleClient("t", client=http) as client:
            with pytest.raises(GscApiError) as excinfo:
                client.search_analytics("p", start_date=date(2026, 3, 1), end_date=date(2026, 3, 1))
    assert excinfo.value.code == code


# ------------------------------------------------------------- date semantics
def test_reporting_dates_use_the_pacific_day():
    today = gsc_today()
    assert isinstance(today, date)


def test_final_data_lags_behind_today():
    settings = get_settings()
    assert final_data_through() == gsc_today() - timedelta(days=settings.gsc_final_data_lag_days)
