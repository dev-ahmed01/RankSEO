"""GA4 OAuth: a thin wrapper around rankseo.gsc.oauth's generalised
functions, not a second implementation of PKCE/state/token-encryption
security logic. Same Google Cloud OAuth client as Search Console
(``google_client_id``/``google_client_secret``), a separate scope grant
and callback path, a separate ``IntegrationConnection`` row.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..config import get_settings
from ..gsc.oauth import (  # noqa: F401 - re-exported for callers
    GoogleNotConfiguredError,
    OAuthError,
    TokenBundle,
    consume_state,
    current_access_token,
    google_configured,
    revoke,
    store_tokens,
)
from ..gsc.oauth import build_authorize_url as _build_authorize_url
from ..gsc.oauth import exchange_code as _exchange_code
from ..models import User

PROVIDER_GA4 = "google_analytics"


def build_authorize_url(
    session: Session, *, user: User, session_id: str, workspace_id: str, redirect_to: str | None = None,
) -> str:
    settings = get_settings()
    return _build_authorize_url(
        session, user=user, session_id=session_id, workspace_id=workspace_id, redirect_to=redirect_to,
        provider=PROVIDER_GA4, scope=settings.ga4_scope, redirect_uri=settings.ga4_redirect_uri,
    )


def exchange_code(code: str, code_verifier: str, *, client: httpx.Client | None = None) -> TokenBundle:
    settings = get_settings()
    return _exchange_code(code, code_verifier, client=client, scope=settings.ga4_scope, redirect_uri=settings.ga4_redirect_uri)


@dataclass(slots=True)
class Ga4Property:
    property_id: str  # e.g. "properties/123456789"
    display_name: str


def list_accessible_properties(access_token: str, *, client: httpx.Client | None = None) -> list[Ga4Property]:
    """GA4 Admin API account summaries - the documented way to enumerate
    every property the connected account can access, mirroring GSC's
    ``sites.list``."""
    settings = get_settings()
    owns = client is None
    http = client or httpx.Client(timeout=30.0, trust_env=False)
    properties: list[Ga4Property] = []
    try:
        page_token: str | None = None
        for _ in range(20):  # bounded pagination, same discipline as GSC's MAX_PAGES_PER_QUERY
            params: dict[str, Any] = {"pageSize": 200}
            if page_token:
                params["pageToken"] = page_token
            response = http.get(
                f"{settings.ga4_admin_api_base}/accountSummaries",
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                params=params,
            )
            if response.status_code >= 400:
                raise OAuthError(f"GA4 Admin API returned {response.status_code}", code="ga4_admin_error")
            payload = response.json() or {}
            for account in payload.get("accountSummaries") or []:
                for prop in account.get("propertySummaries") or []:
                    pid = prop.get("property")
                    if pid:
                        properties.append(Ga4Property(property_id=pid, display_name=prop.get("displayName", pid)))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
    finally:
        if owns:
            http.close()
    return properties
