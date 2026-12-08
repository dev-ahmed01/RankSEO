"""Phase 10: GA4 ingestion, conversion intelligence, attribution,
forecasting, commercial opportunity prioritisation, and ROI reporting.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from rankseo.ga4.client import Ga4ReportPage, Ga4Row
from rankseo.ga4.ingest import ingest_page_daily, ingest_site_daily
from rankseo.models import (
    OPP_NEW,
    BusinessProfile,
    ConversionEvent,
    ConversionGoalMapping,
    Ga4PageDaily,
    Ga4SiteDaily,
    Opportunity,
    Page,
    SearchPageDaily,
    SearchSiteDaily,
    SeoCostEntry,
    Site,
    Workspace,
)
from rankseo.revenue.attribution import page_commercial_performance
from rankseo.revenue.conversions import record_event
from rankseo.revenue.forecasting import compute_forecast
from rankseo.revenue.opportunities import commercial_adjustment_for
from rankseo.revenue.reporting import build_roi_report_csv

ORIGIN = "https://revenue.rankseo.test"


def _seed_site(session) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Revenue fixture", slug=f"revenue-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Revenue site", origin=ORIGIN, url_prefix=f"{ORIGIN}/",
        property_key=f"{ORIGIN}/{unique}/", is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    session.add(BusinessProfile(workspace_id=workspace.id, site_id=site.id, business_name="Fixture Co"))
    session.flush()
    return site


def _page(session, site: Site, path: str) -> Page:
    page = Page(
        workspace_id=site.workspace_id, site_id=site.id, url=f"{ORIGIN}{path}", url_path=path,
        status_code=200, title=f"Title {path}", is_active=True,
    )
    session.add(page)
    session.flush()
    return page


# -------------------------------------------------------------------- GA4 ingestion
def test_ga4_site_daily_ingestion_is_idempotent(session):
    site = _seed_site(session)
    page = Ga4ReportPage(rows=[Ga4Row(dimensions=["20260301"], sessions=100, engaged_sessions=80, key_events=5, conversions=5, revenue=250.0)])
    first = ingest_site_daily(session, site=site, page=page, source="ga4_api", import_id=None)
    second = ingest_site_daily(session, site=site, page=page, source="ga4_api", import_id=None)
    assert first.rows_accepted == 1
    assert second.rows_replaced == 1
    rows = list(session.execute(select(Ga4SiteDaily).where(Ga4SiteDaily.site_id == site.id)).scalars())
    assert len(rows) == 1
    assert rows[0].organic_sessions == 100
    assert rows[0].revenue == 250.0


def test_ga4_page_daily_resolves_to_existing_page(session):
    site = _seed_site(session)
    page = _page(session, site, "/landing")
    report = Ga4ReportPage(rows=[Ga4Row(dimensions=["20260301", "/landing"], sessions=50, engaged_sessions=40, key_events=2, conversions=2, revenue=100.0)])
    ingest_page_daily(session, site=site, page=report, source="ga4_api", import_id=None)
    row = session.execute(select(Ga4PageDaily).where(Ga4PageDaily.site_id == site.id)).scalar_one()
    assert row.page_id == page.id


def test_ga4_page_daily_unmatched_page_stays_unlinked(session):
    site = _seed_site(session)
    report = Ga4ReportPage(rows=[Ga4Row(dimensions=["20260301", "/unknown-page"], sessions=10, engaged_sessions=5, key_events=0, conversions=0, revenue=None)])
    ingest_page_daily(session, site=site, page=report, source="ga4_api", import_id=None)
    row = session.execute(select(Ga4PageDaily).where(Ga4PageDaily.site_id == site.id)).scalar_one()
    assert row.page_id is None


# -------------------------------------------------------------- conversion intelligence
def test_unmapped_event_defaults_to_unqualified_enquiry(session):
    site = _seed_site(session)
    recorded = record_event(session, site=site, source="webhook", external_id="evt-1", source_event_name="whatsapp_click", occurred_at=datetime.now(timezone.utc))
    assert recorded.event.conversion_type == "enquiry"
    assert recorded.event.is_qualified is False


def test_mapped_event_is_qualified_per_configuration(session):
    site = _seed_site(session)
    session.add(ConversionGoalMapping(workspace_id=site.workspace_id, site_id=site.id, source_event_name="booking_confirmed", conversion_type="booking", is_qualified=True))
    session.flush()
    recorded = record_event(session, site=site, source="webhook", external_id="evt-2", source_event_name="booking_confirmed", occurred_at=datetime.now(timezone.utc), value=500.0, currency="GBP")
    assert recorded.event.conversion_type == "booking"
    assert recorded.event.is_qualified is True
    assert recorded.event.value == 500.0


def test_conversion_event_dedupes_on_external_id(session):
    site = _seed_site(session)
    now = datetime.now(timezone.utc)
    first = record_event(session, site=site, source="webhook", external_id="evt-dup", source_event_name="contact_form", occurred_at=now)
    second = record_event(session, site=site, source="webhook", external_id="evt-dup", source_event_name="contact_form", occurred_at=now)
    assert first.is_new is True
    assert second.is_new is False
    assert first.event.id == second.event.id
    rows = list(session.execute(select(ConversionEvent).where(ConversionEvent.site_id == site.id)).scalars())
    assert len(rows) == 1


def test_conversion_event_resolves_page_by_url(session):
    site = _seed_site(session)
    page = _page(session, site, "/contact")
    recorded = record_event(session, site=site, source="webhook", external_id="evt-3", source_event_name="contact_form", occurred_at=datetime.now(timezone.utc), page_url=f"{ORIGIN}/contact")
    assert recorded.event.page_id == page.id


def test_conversion_isolated_per_tenant(session):
    site_a = _seed_site(session)
    site_b = _seed_site(session)
    record_event(session, site=site_a, source="webhook", external_id="evt-shared-id", source_event_name="contact_form", occurred_at=datetime.now(timezone.utc))
    assert session.execute(select(ConversionEvent).where(ConversionEvent.site_id == site_b.id)).first() is None


# -------------------------------------------------------------- attribution
def test_attribution_requires_both_ga4_and_search_data(session):
    site = _seed_site(session)
    page = _page(session, site, "/landing2")
    today = date.today()
    session.add(Ga4PageDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, page_path="/landing2", page_path_hash="h1", page_id=page.id, organic_sessions=100, conversions=10, revenue=500.0, source="ga4_api"))
    session.add(SearchPageDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, page_id=page.id, page_url=page.url, page_url_hash="h1", clicks=80, impressions=1000, source="fixture"))
    session.flush()
    results = page_commercial_performance(session, site=site, window_start=today - timedelta(days=1), window_end=today)
    assert len(results) == 1
    assert results[0].organic_sessions == 100
    assert results[0].conversion_rate == 0.1
    assert results[0].revenue_per_organic_session == 5.0
    assert results[0].search_clicks == 80


def test_attribution_excludes_pages_with_no_ga4_data(session):
    site = _seed_site(session)
    page = _page(session, site, "/search-only")
    today = date.today()
    session.add(SearchPageDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, page_id=page.id, page_url=page.url, page_url_hash="h2", clicks=5, impressions=100, source="fixture"))
    session.flush()
    results = page_commercial_performance(session, site=site, window_start=today, window_end=today)
    assert results == []


def test_attribution_route_serialises_real_results(session):
    """GET /sites/{id}/revenue/attribution, called through the actual
    route function (not page_commercial_performance directly, which
    every other attribution test in this file uses) - this is the path
    that crashed with AttributeError on PageCommercialPerformance's
    __dict__ (a slots=True dataclass has none), only visible once a
    result row actually exists to serialise."""
    from rankseo.api.revenue import get_attribution
    from rankseo.deps import Principal, SiteContext, WorkspaceContext
    from rankseo.models import User

    site = _seed_site(session)
    page = _page(session, site, "/route-landing")
    today = date.today()
    session.add(Ga4PageDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, page_path="/route-landing", page_path_hash="h3", page_id=page.id, organic_sessions=50, conversions=5, revenue=250.0, source="ga4_api"))
    session.add(SearchPageDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, page_id=page.id, page_url=page.url, page_url_hash="h3", clicks=40, impressions=500, source="fixture"))
    session.flush()

    user = User(email="attrib@example.test", email_normalised="attrib@example.test", password_hash="x")
    session.add(user)
    session.flush()
    workspace = session.get(Workspace, site.workspace_id)
    context = SiteContext(site=site, workspace=WorkspaceContext(workspace=workspace, role="owner", principal=Principal(user=user, session=None)))

    results = get_attribution(context, session, window_days=28)
    assert len(results) == 1
    assert results[0].page_id == page.id
    assert results[0].organic_sessions == 50


# -------------------------------------------------------------- forecasting
def test_forecast_insufficient_data_with_no_history(session):
    site = _seed_site(session)
    snapshot = compute_forecast(session, site=site)
    assert snapshot.is_provisional is True
    assert snapshot.scenarios == {}


def test_forecast_computes_three_scenarios_with_real_history(session):
    site = _seed_site(session)
    today = date.today()
    for i in range(30):
        session.add(SearchSiteDaily(workspace_id=site.workspace_id, site_id=site.id, date=today - timedelta(days=i), clicks=50, impressions=1000, source="fixture"))
    session.flush()
    snapshot = compute_forecast(session, site=site, conversion_rate=0.05, revenue_per_conversion=100.0, currency="GBP")
    assert set(snapshot.scenarios.keys()) == {"conservative", "baseline", "optimistic"}
    assert snapshot.scenarios["optimistic"]["projected_clicks"] > snapshot.scenarios["conservative"]["projected_clicks"]
    for scenario in snapshot.scenarios.values():
        assert scenario["projected_revenue"] is not None
        assert "confidence" in scenario


def test_forecast_never_claims_certainty_without_conversion_rate(session):
    site = _seed_site(session)
    today = date.today()
    for i in range(30):
        session.add(SearchSiteDaily(workspace_id=site.workspace_id, site_id=site.id, date=today - timedelta(days=i), clicks=50, impressions=1000, source="fixture"))
    session.flush()
    snapshot = compute_forecast(session, site=site)
    for scenario in snapshot.scenarios.values():
        assert scenario["projected_conversions"] is None
        assert scenario["projected_revenue"] is None


# -------------------------------------------------------- commercial opportunity scoring
def test_commercial_adjustment_zero_without_conversion_data(session):
    site = _seed_site(session)
    page = _page(session, site, "/opp-page")
    opp = Opportunity(workspace_id=site.workspace_id, site_id=site.id, dedupe_key="k1", type="high_impressions_low_ctr", page_id=page.id, title="t", recommended_action="metadata", score=50.0, score_display=50, status=OPP_NEW)
    session.add(opp)
    session.flush()
    result = commercial_adjustment_for(session, opportunity=opp)
    assert result.adjustment == 0.0
    assert result.confidence == "insufficient_evidence"


def test_commercial_adjustment_bounded_and_positive_with_real_conversions(session):
    site = _seed_site(session)
    page = _page(session, site, "/opp-page2")
    today = date.today()
    session.add(Ga4PageDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, page_path="/opp-page2", page_path_hash="h3", page_id=page.id, organic_sessions=300, conversions=30, revenue=3000.0, source="ga4_api"))
    for i in range(12):
        session.add(ConversionEvent(workspace_id=site.workspace_id, site_id=site.id, external_id=f"q{i}", source="webhook", conversion_type="booking", is_qualified=True, occurred_at=datetime.now(timezone.utc), page_id=page.id))
    session.flush()
    opp = Opportunity(workspace_id=site.workspace_id, site_id=site.id, dedupe_key="k2", type="high_impressions_low_ctr", page_id=page.id, title="t", recommended_action="metadata", score=50.0, score_display=50, status=OPP_NEW)
    session.add(opp)
    session.flush()
    result = commercial_adjustment_for(session, opportunity=opp)
    assert 0 < result.adjustment <= 8.0
    assert result.confidence in ("medium", "high")


def test_commercial_adjustment_never_applies_to_excluded_opportunity(session):
    site = _seed_site(session)
    page = _page(session, site, "/excluded-opp")
    opp = Opportunity(workspace_id=site.workspace_id, site_id=site.id, dedupe_key="k3", type="geographic_opportunity", page_id=page.id, title="t", recommended_action="metadata", status=OPP_NEW, is_excluded=True, exclusion_reasons=["excluded_location"])
    session.add(opp)
    session.flush()
    result = commercial_adjustment_for(session, opportunity=opp)
    assert result.adjustment == 0.0
    assert result.confidence == "not_applicable"


# -------------------------------------------------------------- ROI reporting
def test_roi_report_csv_unavailable_without_cost_or_revenue(session):
    site = _seed_site(session)
    today = date.today()
    csv_text = build_roi_report_csv(session, site=site, period_start=today - timedelta(days=28), period_end=today)
    assert "roi" in csv_text
    assert "unavailable" in csv_text


def test_roi_report_csv_computes_observed_roi_with_real_cost_and_revenue(session):
    site = _seed_site(session)
    today = date.today()
    session.add(Ga4SiteDaily(workspace_id=site.workspace_id, site_id=site.id, date=today, organic_sessions=500, conversions=20, revenue=2000.0, source="ga4_api"))
    session.add(SeoCostEntry(workspace_id=site.workspace_id, site_id=site.id, period_start=today - timedelta(days=28), period_end=today, amount=500.0, currency="GBP"))
    session.flush()
    csv_text = build_roi_report_csv(session, site=site, period_start=today - timedelta(days=28), period_end=today)
    assert "observed" in csv_text
    assert "2000" in csv_text or "2000.0" in csv_text
