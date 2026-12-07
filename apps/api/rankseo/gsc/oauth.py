"""Server-side Google OAuth 2.0 (authorization code + PKCE) for Search Console.

Security properties:

* the ``state`` value is random, hashed at rest, bound to the authenticated
  user **and** their session id, single-use, and expires in 10 minutes
* PKCE S256 is always used
* only the read-only ``webmasters.readonly`` scope is requested, and the scope
  actually granted is verified before the connection is marked connected
* refresh tokens are encrypted with a key from the environment (Fernet);
  nothing token-shaped is ever logged
* the browser never receives a token — it only receives connection status
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..models import IntegrationConnection, OAuthState, User
from ..security import decrypt_secret, encrypt_secret, generate_token, hash_token, pkce_pair

log = logging.getLogger(__name__)

PROVIDER_GOOGLE = "google_search_console"
STATE_TTL_MINUTES = 10


class OAuthError(Exception):
    def __init__(self, message: str, *, code: str = "oauth_error") -> None:
        super().__init__(message)
        self.code = code


class GoogleNotConfiguredError(OAuthError):
    def __init__(self) -> None:
        super().__init__(
            "Google OAuth is not configured. Set RANKSEO_GOOGLE_CLIENT_ID and "
            "RANKSEO_GOOGLE_CLIENT_SECRET (see docs/architecture.md).",
            code="google_not_configured",
        )


@dataclass(slots=True)
class TokenBundle:
    access_token: str
    refresh_token: str | None
    expires_in: int
    scope: str
    token_type: str = "Bearer"


def google_configured() -> bool:
    settings = get_settings()
    return bool(settings.google_client_id and settings.google_client_secret)


def build_authorize_url(
    session: Session,
    *,
    user: User,
    session_id: str,
    workspace_id: str,
    redirect_to: str | None = None,
    provider: str = PROVIDER_GOOGLE,
    scope: str | None = None,
    redirect_uri: str | None = None,
) -> str:
    """Builds a Google OAuth authorize URL with PKCE + bound, single-use
    state. Generalised (``provider``/``scope``/``redirect_uri``
    parameters, all defaulting to the original Search Console values) so
    Phase 10's GA4 connection reuses this exact security-critical logic
    rather than a second, parallel implementation - see
    ``rankseo/ga4/oauth.py``, which is a thin wrapper around this
    function and ``exchange_code`` below, not a reimplementation.
    """
    settings = get_settings()
    if not google_configured():
        raise GoogleNotConfiguredError()
    state = generate_token(32)
    verifier, challenge = pkce_pair()
    session.add(
        OAuthState(
            state_hash=hash_token(state),
            code_verifier=verifier,
            provider=provider,
            user_id=user.id,
            session_id=session_id,
            workspace_id=workspace_id,
            redirect_to=redirect_to,
            expires_at=utcnow() + timedelta(minutes=STATE_TTL_MINUTES),
        )
    )
    session.flush()
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri or settings.google_redirect_uri,
        "response_type": "code",
        "scope": scope or settings.gsc_scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "false",
    }
    return f"{settings.google_oauth_authorize_url}?{urlencode(params)}"


def consume_state(session: Session, *, state: str, user_id: str, session_id: str) -> OAuthState:
    record = session.execute(
        select(OAuthState).where(OAuthState.state_hash == hash_token(state))
    ).scalar_one_or_none()
    if record is None:
        raise OAuthError("Unknown or already-used OAuth state", code="invalid_state")
    if record.consumed_at is not None:
        raise OAuthError("OAuth state has already been used", code="state_replayed")
    if record.expires_at <= utcnow():
        raise OAuthError("OAuth state expired; start the connection again", code="state_expired")
    if record.user_id != user_id or record.session_id != session_id:
        raise OAuthError("OAuth state does not belong to this session", code="state_mismatch")
    record.consumed_at = utcnow()
    session.flush()
    return record


def exchange_code(
    code: str, code_verifier: str, *, client: httpx.Client | None = None,
    scope: str | None = None, redirect_uri: str | None = None,
) -> TokenBundle:
    settings = get_settings()
    if not google_configured():
        raise GoogleNotConfiguredError()
    required_scope = scope or settings.gsc_scope
    data = {
        "code": code,
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret,
        "redirect_uri": redirect_uri or settings.google_redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }
    payload = _token_request(settings.google_oauth_token_url, data, client=client)
    granted = payload.get("scope", "")
    if required_scope not in granted.split():
        raise OAuthError(
            f"The required read-only scope was not granted (received: {granted or 'none'})",
            code="scope_not_granted",
        )
    return TokenBundle(
        access_token=payload["access_token"],
        refresh_token=payload.get("refresh_token"),
        expires_in=int(payload.get("expires_in", 3600)),
        scope=granted,
        token_type=payload.get("token_type", "Bearer"),
    )


def refresh_access_token(refresh_token: str, *, client: httpx.Client | None = None) -> TokenBundle:
    settings = get_settings()
    if not google_configured():
        raise GoogleNotConfiguredError()
    data = {
        "refresh_token": refresh_token,
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret,
        "grant_type": "refresh_token",
    }
    payload = _token_request(settings.google_oauth_token_url, data, client=client)
    return TokenBundle(
        access_token=payload["access_token"],
        refresh_token=payload.get("refresh_token") or refresh_token,
        expires_in=int(payload.get("expires_in", 3600)),
        scope=payload.get("scope", settings.gsc_scope),
    )


def _token_request(url: str, data: dict[str, str], *, client: httpx.Client | None) -> dict[str, Any]:
    owns = client is None
    http = client or httpx.Client(timeout=20.0, trust_env=False)
    try:
        response = http.post(url, data=data, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OAuthError(f"Could not reach Google's token endpoint: {type(exc).__name__}", code="network") from exc
    finally:
        if owns:
            http.close()
    if response.status_code >= 400:
        detail = _safe_error(response)
        if detail in ("invalid_grant", "unauthorized_client"):
            raise OAuthError(
                "Google rejected the credentials; the user may have revoked access. Reconnect the integration.",
                code="invalid_grant",
            )
        raise OAuthError(f"Google token endpoint returned {response.status_code} ({detail})", code="token_error")
    try:
        payload = response.json()
    except ValueError as exc:
        raise OAuthError("Google token endpoint returned a non-JSON response", code="token_error") from exc
    if "access_token" not in payload:
        raise OAuthError("Google token response contained no access token", code="token_error")
    return payload


def _safe_error(response: httpx.Response) -> str:
    """Extract an error code without ever echoing a token back into logs."""
    try:
        body = response.json()
    except ValueError:
        return "unparseable_error"
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return str(error.get("status") or error.get("message", ""))[:120]
        return str(error or "")[:120]
    return "unknown_error"


def revoke(token: str, *, client: httpx.Client | None = None) -> bool:
    settings = get_settings()
    owns = client is None
    http = client or httpx.Client(timeout=15.0, trust_env=False)
    try:
        response = http.post(settings.google_oauth_revoke_url, data={"token": token})
        return response.status_code < 400
    except httpx.HTTPError:
        return False
    finally:
        if owns:
            http.close()


# ------------------------------------------------------- connection management
def store_tokens(
    session: Session,
    connection: IntegrationConnection,
    bundle: TokenBundle,
    *,
    account_email: str | None = None,
    properties: list[str] | None = None,
    user: User | None = None,
) -> IntegrationConnection:
    connection.access_token_encrypted = encrypt_secret(bundle.access_token)
    connection.access_token_expires_at = utcnow() + timedelta(seconds=max(bundle.expires_in - 60, 60))
    if bundle.refresh_token:
        connection.refresh_token_encrypted = encrypt_secret(bundle.refresh_token)
    connection.scopes = sorted(set(bundle.scope.split())) if bundle.scope else []
    connection.status = "connected"
    connection.connected_at = connection.connected_at or utcnow()
    connection.last_error = None
    if account_email:
        connection.external_account = account_email
    if properties is not None:
        connection.available_properties = properties
    if user is not None:
        connection.connected_by_id = user.id
    session.flush()
    return connection


def current_access_token(
    session: Session, connection: IntegrationConnection, *, client: httpx.Client | None = None
) -> str:
    """Return a usable access token, refreshing it when it is close to expiry."""
    if connection.status in ("revoked", "disconnected"):
        raise OAuthError("This Google connection has been disconnected", code="disconnected")
    token = decrypt_secret(connection.access_token_encrypted)
    expires_at = connection.access_token_expires_at
    if token and expires_at and expires_at > utcnow():
        return token
    refresh_token = decrypt_secret(connection.refresh_token_encrypted)
    if not refresh_token:
        connection.status = "error"
        connection.last_error = "No refresh token stored; reconnect the Google integration."
        session.flush()
        raise OAuthError(connection.last_error, code="reconnect_required")
    try:
        bundle = refresh_access_token(refresh_token, client=client)
    except OAuthError as exc:
        connection.status = "revoked" if exc.code == "invalid_grant" else "error"
        connection.last_error = str(exc)
        session.flush()
        raise
    store_tokens(session, connection, bundle)
    session.flush()
    return bundle.access_token


def disconnect(session: Session, connection: IntegrationConnection, *, client: httpx.Client | None = None) -> None:
    refresh_token = decrypt_secret(connection.refresh_token_encrypted)
    if refresh_token and google_configured():
        revoke(refresh_token, client=client)
    connection.refresh_token_encrypted = None
    connection.access_token_encrypted = None
    connection.access_token_expires_at = None
    connection.status = "disconnected"
    connection.last_error = None
    session.flush()
