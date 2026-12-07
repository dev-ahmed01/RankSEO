"""Phase 10.2: conversion intelligence.

Records real conversion events from three sources (GA4 key events,
CSV import, or an authenticated webhook) with a single, shared
classification step: ``ConversionGoalMapping`` decides whether a raw
source event name counts as a qualified conversion, and that mapping is
something a business configures explicitly - it is never assumed. A
GA4 event named "whatsapp_click" and one named "booking_confirmed" are
both just "a thing that happened" until a human maps the first to
``enquiry``/unqualified and the second to ``booking``/qualified. An
unmapped event name is recorded as ``conversion_type="enquiry"``,
``is_qualified=False`` - visible, never silently dropped, never silently
promoted to "qualified" either.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ConversionEvent, ConversionGoalMapping, Page, Site

DEFAULT_UNMAPPED_TYPE = "enquiry"


@dataclass(slots=True)
class RecordedEvent:
    event: ConversionEvent
    is_new: bool


def classify(session: Session, *, site: Site, source_event_name: str) -> tuple[str, bool]:
    mapping = session.execute(
        select(ConversionGoalMapping).where(
            ConversionGoalMapping.site_id == site.id, ConversionGoalMapping.source_event_name == source_event_name,
        )
    ).scalar_one_or_none()
    if mapping is None:
        return DEFAULT_UNMAPPED_TYPE, False
    return mapping.conversion_type, mapping.is_qualified


def _resolve_page(session: Session, site: Site, page_url: str | None) -> str | None:
    if not page_url:
        return None
    # page_url may be a full URL (webhook/GA4) or already a bare path
    # (manual entry) - urlsplit handles both: a bare path has no scheme/
    # netloc, so .path is just the input unchanged.
    path = urlsplit(page_url).path.rstrip("/") or "/"
    page = session.execute(
        select(Page).where(Page.site_id == site.id, Page.url_path.in_([path, path + "/"]))
    ).scalars().first()
    return page.id if page else None


def record_event(
    session: Session, *, site: Site, source: str, external_id: str, source_event_name: str,
    occurred_at: datetime, page_url: str | None = None, value: float | None = None,
    currency: str | None = None, raw_payload: dict | None = None,
) -> RecordedEvent:
    """Idempotent on (site_id, source, external_id) - a replayed webhook
    delivery or a re-imported CSV row never creates a duplicate row."""
    existing = session.execute(
        select(ConversionEvent).where(
            ConversionEvent.site_id == site.id, ConversionEvent.source == source, ConversionEvent.external_id == external_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return RecordedEvent(event=existing, is_new=False)

    conversion_type, is_qualified = classify(session, site=site, source_event_name=source_event_name)
    event = ConversionEvent(
        workspace_id=site.workspace_id, site_id=site.id, external_id=external_id, source=source,
        conversion_type=conversion_type, is_qualified=is_qualified, occurred_at=occurred_at,
        page_url=page_url, page_id=_resolve_page(session, site, page_url), value=value, currency=currency,
        raw_payload=raw_payload or {},
    )
    session.add(event)
    session.flush()
    return RecordedEvent(event=event, is_new=True)
