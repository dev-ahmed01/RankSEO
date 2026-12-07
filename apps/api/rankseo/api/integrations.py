"""Google Search Console integration endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..audit import record_audit
from ..config import get_settings
from ..deps import (
    SessionDep,
    SiteEditorDep,
    WorkspaceCsrfDep,
    WorkspaceDep,
    WorkspaceOwnerDep,
    api_error,
    get_principal,
)
from ..gsc import oauth as oauth_module
from ..gsc.client import GscApiError, SearchConsoleClient
from ..gsc.ingest import coverage_for
from ..jobs import DuplicateJobError, enqueue
from ..models import (
    DATA_SOURCE_GSC_API,
    DATA_SOURCE_GSC_CSV,
    IntegrationConnection,
    Site,
)
from ..schemas import (
    GoogleAuthorizeOut,
    IntegrationStatusOut,
    MarketplaceEntryOut,
    SelectPropertyRequest,
    SyncRequest,
)
from ..tasks import JOB_GSC_SYNC

log = logging.getLogger(__name__)
router = APIRouter(tags=["integrations"])

SETUP_HINT = (
    "Create an OAuth client (type: Web application) in Google Cloud Console, enable the "
    "Search Console API, add the redirect URI shown in docs/architecture.md, then set "
    "RANKSEO_GOOGLE_CLIENT_ID and RANKSEO_GOOGLE_CLIENT_SECRET."
)


def _connection(db: SessionDep, workspace_id: str) -> IntegrationConnection | None:
    return db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.workspace_id == workspace_id,
            IntegrationConnection.provider == oauth_module.PROVIDER_GOOGLE,
        )
    ).scalar_one_or_none()


@router.get("/workspaces/{workspace_id}/integrations/google", response_model=IntegrationStatusOut)
def google_status(context: WorkspaceDep, db: SessionDep) -> IntegrationStatusOut:
    connection = _connection(db, context.id)
    configured = oauth_module.google_configured()
    sites = list(
        db.execute(select(Site).where(Site.workspace_id == context.id, Site.archived_at.is_(None))).scalars()
    )
    coverage = []
    for site in sites:
        coverage.append(
            {
                "site_id": site.id,
                "site_name": site.name,
                "gsc_property_id": site.gsc_property_id,
                "sources": [
                    coverage_for(db, site, DATA_SOURCE_GSC_API),
                    coverage_for(db, site, DATA_SOURCE_GSC_CSV),
                ],
            }
        )
    return IntegrationStatusOut(
        provider=oauth_module.PROVIDER_GOOGLE,
        configured=configured,
        status=connection.status if connection else ("not_connected" if configured else "not_configured"),
        external_account=connection.external_account if connection else None,
        scopes=list(connection.scopes or []) if connection else [],
        available_properties=list(connection.available_properties or []) if connection else [],
        connected_at=connection.connected_at if connection else None,
        last_sync_at=connection.last_sync_at if connection else None,
        last_error=connection.last_error if connection else None,
        coverage=coverage,
        setup_hint=None if configured else SETUP_HINT,
    )


@router.post(
    "/workspaces/{workspace_id}/integrations/google/authorize", response_model=GoogleAuthorizeOut
)
def google_authorize(context: WorkspaceOwnerDep, db: SessionDep) -> GoogleAuthorizeOut:
    """Build the consent URL. Only owners may connect workspace credentials."""
    try:
        url = oauth_module.build_authorize_url(
            db,
            user=context.principal.user,
            session_id=context.principal.session.id,
            workspace_id=context.id,
        )
    except oauth_module.GoogleNotConfiguredError as exc:
        raise api_error(503, "google_not_configured", str(exc), hint=SETUP_HINT) from exc
    record_audit(
        db,
        workspace_id=context.id,
        action="integration.google_authorize_started",
        actor=context.principal.user,
        target_type="integration",
        target_id=oauth_module.PROVIDER_GOOGLE,
        summary="Started Google Search Console connection",
    )
    db.commit()
    return GoogleAuthorizeOut(authorize_url=url)


@router.get("/integrations/google/callback")
def google_callback(
    request: Request,
    db: SessionDep,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
):
    """OAuth redirect target. Verifies state against the authenticated session."""
    settings = get_settings()
    frontend = settings.allowed_origins[0] if settings.allowed_origins else "http://localhost:3000"

    def redirect(status_value: str, detail: str = "") -> RedirectResponse:
        from urllib.parse import urlencode

        query = urlencode({"google": status_value, "detail": detail[:200]})
        return RedirectResponse(url=f"{frontend}/integrations?{query}", status_code=302)

    if error:
        return redirect("denied", f"Google returned '{error}'.")
    if not code or not state:
        return redirect("error", "The callback was missing the code or state parameter.")

    try:
        principal = get_principal(request, db, request.cookies.get(settings.session_cookie_name))
    except Exception:  # noqa: BLE001 - an unauthenticated callback must not be trusted
        return redirect("error", "Sign in first, then start the connection again.")

    try:
        record = oauth_module.consume_state(
            db, state=state, user_id=principal.user.id, session_id=principal.session.id
        )
    except oauth_module.OAuthError as exc:
        db.commit()
        return redirect("error", str(exc))

    try:
        bundle = oauth_module.exchange_code(code, record.code_verifier)
    except oauth_module.OAuthError as exc:
        db.commit()
        return redirect("error", str(exc))

    connection = _connection(db, record.workspace_id)
    if connection is None:
        connection = IntegrationConnection(
            workspace_id=record.workspace_id, provider=oauth_module.PROVIDER_GOOGLE
        )
        db.add(connection)
        db.flush()

    # Verify the grant actually works and read the real property list before
    # claiming "connected".
    try:
        with SearchConsoleClient(bundle.access_token) as client:
            entries = client.list_sites()
    except GscApiError as exc:
        connection.status = "error"
        connection.last_error = f"Token obtained but the Search Console API rejected it: {exc}"
        db.commit()
        return redirect("error", connection.last_error)

    readable = [
        entry["property_id"]
        for entry in entries
        if entry["permission_level"] in ("siteOwner", "siteFullUser", "siteRestrictedUser")
    ]
    oauth_module.store_tokens(
        db, connection, bundle, properties=readable, user=principal.user
    )
    record_audit(
        db,
        workspace_id=record.workspace_id,
        action="integration.google_connected",
        actor=principal.user,
        target_type="integration",
        target_id=connection.id,
        summary=f"Connected Google Search Console with {len(readable)} readable property(ies)",
        metadata={"properties": readable[:50], "scopes": connection.scopes},
    )
    db.commit()
    return redirect("connected", f"{len(readable)} property(ies) available.")


@router.post("/workspaces/{workspace_id}/integrations/google/refresh-properties", response_model=IntegrationStatusOut)
def refresh_properties(context: WorkspaceOwnerDep, db: SessionDep) -> IntegrationStatusOut:
    connection = _connection(db, context.id)
    if connection is None or connection.status != "connected":
        raise api_error(409, "not_connected", "Connect Google Search Console first.")
    try:
        token = oauth_module.current_access_token(db, connection)
        with SearchConsoleClient(token) as client:
            entries = client.list_sites()
    except (oauth_module.OAuthError, GscApiError) as exc:
        connection.last_error = str(exc)
        db.commit()
        raise api_error(502, "google_unavailable", str(exc)) from exc
    connection.available_properties = [
        entry["property_id"]
        for entry in entries
        if entry["permission_level"] in ("siteOwner", "siteFullUser", "siteRestrictedUser")
    ]
    connection.last_error = None
    db.commit()
    return google_status(context, db)


@router.post("/workspaces/{workspace_id}/integrations/google/select-property", status_code=status.HTTP_200_OK)
def select_property(
    payload: SelectPropertyRequest, context: WorkspaceCsrfDep, db: SessionDep
) -> dict[str, object]:
    """Attach a verified Search Console property to a site in this workspace."""
    context.require("editor")
    site = db.execute(
        select(Site).where(Site.id == payload.site_id, Site.workspace_id == context.id)
    ).scalar_one_or_none()
    if site is None:
        raise api_error(404, "site_not_found", "Site not found in this workspace.")
    connection = _connection(db, context.id)
    if connection is None or connection.status != "connected":
        raise api_error(409, "not_connected", "Connect Google Search Console first.")
    if payload.property_id not in (connection.available_properties or []):
        raise api_error(
            403,
            "property_not_permitted",
            "The connected Google account does not have read access to that property.",
            field="property_id",
        )
    previous = site.gsc_property_id
    site.gsc_property_id = payload.property_id
    record_audit(
        db,
        workspace_id=context.id,
        action="integration.property_selected",
        actor=context.principal.user,
        target_type="site",
        target_id=site.id,
        summary=f"Selected property {payload.property_id} for {site.name}",
        previous_value={"gsc_property_id": previous},
        new_value={"gsc_property_id": payload.property_id},
    )
    db.commit()
    return {"site_id": site.id, "gsc_property_id": site.gsc_property_id}


@router.post("/workspaces/{workspace_id}/integrations/google/disconnect", status_code=status.HTTP_200_OK)
def disconnect_google(context: WorkspaceOwnerDep, db: SessionDep) -> dict[str, str]:
    connection = _connection(db, context.id)
    if connection is None:
        raise api_error(404, "not_connected", "There is no Google connection to disconnect.")
    oauth_module.disconnect(db, connection)
    record_audit(
        db,
        workspace_id=context.id,
        action="integration.google_disconnected",
        actor=context.principal.user,
        target_type="integration",
        target_id=connection.id,
        summary="Disconnected Google Search Console and revoked the stored token",
    )
    db.commit()
    return {"status": connection.status}


@router.post("/sites/{site_id}/search/sync", status_code=status.HTTP_202_ACCEPTED)
def start_sync(payload: SyncRequest, context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    context.require_verified()
    if not context.site.gsc_property_id:
        raise api_error(
            409,
            "property_not_selected",
            "Select the Search Console property for this site first.",
            hint="POST /workspaces/{workspace_id}/integrations/google/select-property",
        )
    connection = _connection(db, context.workspace_id)
    if connection is None or connection.status != "connected":
        raise api_error(
            409,
            "not_connected",
            "Google Search Console is not connected for this workspace. "
            "You can import a CSV export instead.",
            hint="POST /sites/{site_id}/search/import/preview",
        )
    try:
        job = enqueue(
            db,
            kind=JOB_GSC_SYNC,
            workspace_id=context.workspace_id,
            site_id=context.id,
            payload={
                "backfill_days": payload.backfill_days,
                "start_date": payload.start_date.isoformat() if payload.start_date else None,
            },
            idempotency_key=f"gsc_sync:{context.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(
            409,
            "sync_already_running",
            "A sync for this site is already queued or running.",
            hint=f"Existing job: {exc.existing.id}",
        ) from exc
    record_audit(
        db,
        workspace_id=context.workspace_id,
        action="search.sync_queued",
        actor=context.workspace.principal.user,
        target_type="site",
        target_id=context.id,
        summary="Queued a Search Console sync",
        metadata={"backfill_days": payload.backfill_days},
    )
    db.commit()
    return {"job_id": job.id, "status": job.status, "queued_at": job.queued_at.isoformat()}


# --------------------------------------------------------------- Phase 11.7
@router.get("/workspaces/{workspace_id}/integrations/marketplace", response_model=list[MarketplaceEntryOut])
def integrations_marketplace(context: WorkspaceDep, db: SessionDep) -> list[MarketplaceEntryOut]:
    """A real status catalog, never a decorative one - every status
    value reflects an actual connection row or an explicit, honest
    'contract_tested'/'planned' label. CLAUDE.md: never display an
    unsupported integration as operational."""
    from ..ga4 import oauth as ga4_oauth

    google_connection = _connection(db, context.id)
    ga4_connection = db.execute(
        select(IntegrationConnection).where(IntegrationConnection.workspace_id == context.id, IntegrationConnection.provider == ga4_oauth.PROVIDER_GA4)
    ).scalar_one_or_none()
    shopify_connection = db.execute(
        select(IntegrationConnection).where(IntegrationConnection.workspace_id == context.id, IntegrationConnection.provider == "shopify")
    ).scalar_one_or_none()

    def _status(connection, configured: bool) -> str:
        if connection and connection.status == "connected":
            return "connected"
        if not configured:
            return "configuration_required"
        return "available"

    return [
        MarketplaceEntryOut(
            provider="google_search_console", display_name="Google Search Console", category="search_data",
            status=_status(google_connection, oauth_module.google_configured()),
            description="Live organic search performance sync (OAuth contract-tested; live account validation pending - see docs/GOOGLE_OAUTH_SETUP.md).",
            docs_url="docs/GOOGLE_OAUTH_SETUP.md",
        ),
        MarketplaceEntryOut(
            provider="google_analytics", display_name="Google Analytics 4", category="revenue",
            status=_status(ga4_connection, bool(get_settings().google_client_id)),
            description="Organic conversion/revenue sync (OAuth contract-tested; live account validation pending - see docs/REVENUE_INTELLIGENCE.md).",
            docs_url="docs/REVENUE_INTELLIGENCE.md",
        ),
        MarketplaceEntryOut(
            provider="connector_nextjs", display_name="Next.js / Node connector", category="publishing",
            status="live_tested",
            description="The reference server-side connector - signed manifest, Ed25519 verification, replay protection. Fully tested, including a real O(1) lookup performance fix.",
            docs_url="docs/CONNECTOR_SDK.md",
        ),
        MarketplaceEntryOut(
            provider="wordpress", display_name="WordPress", category="publishing",
            status="contract_tested",
            description="A real WordPress plugin exists (packages/wordpress-connector) implementing the same manifest protocol - not yet tested against a live WordPress installation.",
            docs_url="docs/WORDPRESS_CONNECTOR.md",
        ),
        MarketplaceEntryOut(
            provider="shopify", display_name="Shopify", category="publishing",
            status=_status(shopify_connection, bool(get_settings().shopify_client_id)),
            description="Approved product/page SEO metadata push via Shopify's Admin API, with rollback. Contract-tested against a mocked transport - not yet tested against a live store.",
            docs_url="docs/SHOPIFY_INTEGRATION.md",
        ),
        MarketplaceEntryOut(
            provider="generic_cms", display_name="Generic CMS (custom)", category="publishing",
            status="planned",
            description="Any CMS can integrate using the documented, framework-agnostic manifest protocol (plain HTTP + Ed25519) - build a new adapter following packages/connector-sdk's pattern. No reference implementation beyond Next.js/WordPress exists yet.",
            docs_url="docs/CONNECTOR_SDK.md",
        ),
    ]
