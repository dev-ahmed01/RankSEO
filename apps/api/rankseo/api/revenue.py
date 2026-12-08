"""Phase 10: GA4 integration, conversion intelligence, attribution,
forecasting, commercial opportunity scoring, and ROI reporting.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..audit import record_audit
from ..config import get_settings
from ..db import utcnow
from ..deps import SessionDep, SiteDep, SiteEditorDep, api_error, get_principal
from ..ga4 import oauth as ga4_oauth
from ..gsc.oauth import OAuthError
from ..jobs import DuplicateJobError, enqueue
from ..models import (
    ConversionEvent,
    ConversionGoalMapping,
    ConversionWebhookSecret,
    IntegrationConnection,
    Site,
)
from ..revenue.attribution import page_commercial_performance
from ..revenue.conversions import record_event
from ..revenue.forecasting import compute_forecast
from ..revenue.reporting import build_roi_report_csv
from ..schemas import (
    CommercialPerformanceOut,
    ConversionEventOut,
    ConversionGoalMappingIn,
    ConversionGoalMappingOut,
    ForecastRequest,
    RevenueForecastOut,
)
from ..security import decrypt_secret, encrypt_secret, generate_token, verify_hmac_signature
from ..tasks import JOB_GA4_SYNC

log = logging.getLogger(__name__)
router = APIRouter(tags=["revenue"])

GA4_WEBHOOK_SIGNATURE_WINDOW_SECONDS = 300


@router.post("/sites/{site_id}/integrations/ga4/connect")
def start_ga4_connect(context: SiteEditorDep, db: SessionDep) -> dict[str, str]:
    try:
        url = ga4_oauth.build_authorize_url(
            db, user=context.workspace.principal.user, session_id=context.workspace.principal.session.id,
            workspace_id=context.workspace_id, redirect_to=f"/integrations?site={context.id}",
        )
    except OAuthError as exc:
        raise api_error(409, exc.code, str(exc)) from exc
    record_audit(
        db, workspace_id=context.workspace_id, action="integration.ga4_authorize_started",
        actor=context.workspace.principal.user, target_type="integration", target_id=ga4_oauth.PROVIDER_GA4,
        summary="Started Google Analytics 4 connection",
    )
    db.commit()
    return {"authorize_url": url}


@router.get("/integrations/ga4/callback")
def ga4_callback(
    request: Request, db: SessionDep, code: str | None = Query(default=None), state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """OAuth redirect target, mirroring integrations.py's Search Console
    callback exactly - same session-bound state verification, same
    redirect-with-status-query pattern."""
    settings = get_settings()
    frontend = settings.allowed_origins[0] if settings.allowed_origins else "http://localhost:3000"

    def redirect(status_value: str, detail: str = "") -> RedirectResponse:
        from urllib.parse import urlencode
        query = urlencode({"ga4": status_value, "detail": detail[:200]})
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
        record = ga4_oauth.consume_state(db, state=state, user_id=principal.user.id, session_id=principal.session.id)
    except OAuthError as exc:
        db.commit()
        return redirect("error", str(exc))
    try:
        bundle = ga4_oauth.exchange_code(code, record.code_verifier)
    except OAuthError as exc:
        db.commit()
        return redirect("error", str(exc))

    connection = db.execute(
        select(IntegrationConnection).where(IntegrationConnection.workspace_id == record.workspace_id, IntegrationConnection.provider == ga4_oauth.PROVIDER_GA4)
    ).scalar_one_or_none()
    if connection is None:
        connection = IntegrationConnection(workspace_id=record.workspace_id, provider=ga4_oauth.PROVIDER_GA4)
        db.add(connection)
        db.flush()
    try:
        properties = ga4_oauth.list_accessible_properties(bundle.access_token)
    except OAuthError:
        properties = []
    ga4_oauth.store_tokens(db, connection, bundle, properties=[p.property_id for p in properties], user=principal.user)
    record_audit(db, workspace_id=record.workspace_id, action="ga4.connected", actor=principal.user, target_type="integration_connection", target_id=connection.id, summary="Connected Google Analytics 4")
    db.commit()
    return redirect("connected")


@router.post("/sites/{site_id}/revenue/sync", status_code=status.HTTP_202_ACCEPTED)
def start_ga4_sync(context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    connection = db.execute(
        select(IntegrationConnection).where(IntegrationConnection.workspace_id == context.workspace_id, IntegrationConnection.provider == ga4_oauth.PROVIDER_GA4)
    ).scalar_one_or_none()
    if connection is None or connection.status != "connected":
        raise api_error(409, "ga4_not_connected", "Connect Google Analytics 4 before syncing.")
    try:
        job = enqueue(
            db, kind=JOB_GA4_SYNC, workspace_id=context.workspace_id, site_id=context.id,
            payload={"trigger": "manual"}, idempotency_key=f"ga4_sync:{context.id}",
            created_by_id=context.workspace.principal.user.id,
        )
    except DuplicateJobError as exc:
        raise api_error(409, "sync_already_queued", "A GA4 sync for this site is already queued or running.", hint=f"Existing job: {exc.existing.id}") from exc
    db.commit()
    return {"job_id": job.id, "status": job.status}


@router.get("/sites/{site_id}/revenue/attribution", response_model=list[CommercialPerformanceOut])
def get_attribution(
    context: SiteDep, db: SessionDep,
    window_days: int = Query(default=28, ge=7, le=180),
) -> list[CommercialPerformanceOut]:
    today = utcnow().date()
    results = page_commercial_performance(db, site=context.site, window_start=today - timedelta(days=window_days), window_end=today)
    # PageCommercialPerformance is a slots=True dataclass - no instance
    # __dict__ (the same bug pattern found and fixed in content.py and
    # tasks.py's content_intelligence job).
    return [CommercialPerformanceOut(**asdict(r)) for r in results]


@router.post("/sites/{site_id}/revenue/forecast", response_model=RevenueForecastOut)
def create_forecast(payload: ForecastRequest, context: SiteEditorDep, db: SessionDep) -> RevenueForecastOut:
    snapshot = compute_forecast(
        db, site=context.site, conversion_rate=payload.conversion_rate,
        revenue_per_conversion=payload.revenue_per_conversion, currency=payload.currency,
    )
    db.commit()
    return RevenueForecastOut.model_validate(snapshot)


@router.get("/sites/{site_id}/revenue/forecast", response_model=RevenueForecastOut | None)
def get_latest_forecast(context: SiteDep, db: SessionDep) -> RevenueForecastOut | None:
    from ..models import RevenueForecastSnapshot
    row = db.execute(
        select(RevenueForecastSnapshot).where(RevenueForecastSnapshot.site_id == context.id, RevenueForecastSnapshot.workspace_id == context.workspace_id)
        .order_by(RevenueForecastSnapshot.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    return RevenueForecastOut.model_validate(row) if row else None


@router.get("/sites/{site_id}/revenue/roi.csv")
def get_roi_csv(
    context: SiteDep, db: SessionDep,
    period_start: date = Query(...), period_end: date = Query(...),
) -> Response:
    csv_text = build_roi_report_csv(db, site=context.site, period_start=period_start, period_end=period_end)
    return Response(content=csv_text, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=rankseo-roi-report.csv"})


# ------------------------------------------------------------ conversion goals
@router.get("/sites/{site_id}/conversions/mappings", response_model=list[ConversionGoalMappingOut])
def list_conversion_mappings(context: SiteDep, db: SessionDep) -> list[ConversionGoalMappingOut]:
    rows = db.execute(select(ConversionGoalMapping).where(ConversionGoalMapping.site_id == context.id, ConversionGoalMapping.workspace_id == context.workspace_id)).scalars()
    return [ConversionGoalMappingOut.model_validate(r) for r in rows]


@router.put("/sites/{site_id}/conversions/mappings", response_model=ConversionGoalMappingOut)
def upsert_conversion_mapping(payload: ConversionGoalMappingIn, context: SiteEditorDep, db: SessionDep) -> ConversionGoalMappingOut:
    existing = db.execute(
        select(ConversionGoalMapping).where(ConversionGoalMapping.site_id == context.id, ConversionGoalMapping.source_event_name == payload.source_event_name)
    ).scalar_one_or_none()
    mapping = existing or ConversionGoalMapping(workspace_id=context.workspace_id, site_id=context.id, source_event_name=payload.source_event_name)
    mapping.conversion_type = payload.conversion_type
    mapping.is_qualified = payload.is_qualified
    mapping.typical_value = payload.typical_value
    mapping.currency = payload.currency
    if existing is None:
        db.add(mapping)
    db.commit()
    return ConversionGoalMappingOut.model_validate(mapping)


@router.get("/sites/{site_id}/conversions", response_model=list[ConversionEventOut])
def list_conversions(context: SiteDep, db: SessionDep, limit: int = Query(default=100, ge=1, le=500)) -> list[ConversionEventOut]:
    rows = db.execute(
        select(ConversionEvent).where(ConversionEvent.site_id == context.id, ConversionEvent.workspace_id == context.workspace_id)
        .order_by(ConversionEvent.occurred_at.desc()).limit(limit)
    ).scalars()
    return [ConversionEventOut.model_validate(r) for r in rows]


@router.post("/sites/{site_id}/conversions/webhook-secret")
def create_or_rotate_webhook_secret(context: SiteEditorDep, db: SessionDep) -> dict[str, str]:
    """Returns the raw secret exactly once, at creation/rotation - like a
    session token or a connector credential, never shown again."""
    secret = generate_token(32)
    existing = db.execute(select(ConversionWebhookSecret).where(ConversionWebhookSecret.site_id == context.id)).scalar_one_or_none()
    row = existing or ConversionWebhookSecret(workspace_id=context.workspace_id, site_id=context.id, secret_encrypted="")
    row.secret_encrypted = encrypt_secret(secret)
    row.is_active = True
    row.created_by_id = context.workspace.principal.user.id
    if existing is None:
        db.add(row)
    db.commit()
    return {"webhook_secret": secret, "webhook_url": f"/api/v1/sites/{context.id}/conversions/webhook"}


# -------------------------------------------------------------- the webhook itself
# Deliberately NOT a SiteDep route - no browser session exists for an
# external CRM/automation calling in. Authenticated by HMAC-SHA256 over
# the raw body instead (see security.hmac_sign), the same
# sender-authentication principle a bearer token gives, without needing
# the caller to send a long-lived secret in a header verbatim (it's used
# to sign, never transmitted).
@router.post("/sites/{site_id}/conversions/webhook", status_code=status.HTTP_202_ACCEPTED)
async def receive_conversion_webhook(site_id: str, request: Request, db: SessionDep) -> dict[str, object]:
    site = db.get(Site, site_id)
    if site is None:
        raise api_error(404, "site_not_found", "Site not found.")
    secret_row = db.execute(select(ConversionWebhookSecret).where(ConversionWebhookSecret.site_id == site_id, ConversionWebhookSecret.is_active.is_(True))).scalar_one_or_none()
    if secret_row is None:
        raise api_error(409, "webhook_not_configured", "No active webhook secret is configured for this site.")

    body = await request.body()
    signature = request.headers.get("x-rankseo-signature", "")
    timestamp_header = request.headers.get("x-rankseo-timestamp", "")
    if not signature or not timestamp_header:
        raise api_error(401, "signature_missing", "Provide X-RankSEO-Signature and X-RankSEO-Timestamp headers.")
    try:
        sent_at = datetime.fromtimestamp(int(timestamp_header), tz=timezone.utc)
    except (ValueError, OverflowError):
        raise api_error(401, "invalid_timestamp", "X-RankSEO-Timestamp must be a Unix timestamp.") from None
    if abs((utcnow() - sent_at).total_seconds()) > GA4_WEBHOOK_SIGNATURE_WINDOW_SECONDS:
        raise api_error(401, "timestamp_out_of_window", "Request timestamp is too old or too far in the future - possible replay.")

    secret = decrypt_secret(secret_row.secret_encrypted)
    signed_payload = f"{timestamp_header}.".encode() + body
    if not secret or not verify_hmac_signature(secret, signed_payload, signature):
        raise api_error(401, "signature_invalid", "HMAC signature did not verify.")

    payload = await request.json()
    external_id = str(payload.get("external_id") or payload.get("id") or "")
    event_name = str(payload.get("event_name") or payload.get("type") or "")
    if not external_id or not event_name:
        raise api_error(422, "invalid_payload", "Payload must include 'external_id' and 'event_name'.")
    occurred_at = utcnow()
    if payload.get("occurred_at"):
        try:
            occurred_at = datetime.fromisoformat(str(payload["occurred_at"]))
        except ValueError:
            pass

    recorded = record_event(
        db, site=site, source="webhook", external_id=external_id, source_event_name=event_name,
        occurred_at=occurred_at, page_url=payload.get("page_url"), value=payload.get("value"),
        currency=payload.get("currency"), raw_payload=payload,
    )
    secret_row.last_used_at = utcnow()
    db.commit()
    return {"recorded": recorded.is_new, "conversion_type": recorded.event.conversion_type, "is_qualified": recorded.event.is_qualified}
