"""Search data ingestion idempotency, grain separation and CSV import."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from rankseo.gsc.csv_import import CsvImportError, sniff_and_parse
from rankseo.gsc.ingest import (
    DailyRow,
    coverage_for,
    ingest_page_daily,
    ingest_page_query_daily,
    ingest_site_daily,
    link_pages_to_search_rows,
    pending_dates,
    update_watermark,
)
from rankseo.metrics import safe_ctr, weighted_position
from rankseo.models import (
    DATA_SOURCE_FIXTURE,
    DATA_SOURCE_GSC_API,
    DATA_SOURCE_GSC_CSV,
    Page,
    SearchPageDaily,
    SearchPageQueryDaily,
    SearchSiteDaily,
    Site,
    Workspace,
)

PREFIX = "https://ingest.test/"
DAY = date(2026, 3, 10)


@pytest.fixture()
def site(session) -> Site:
    workspace = Workspace(name="Ingest", slug="ingest-test", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id,
        name="Ingest site",
        origin="https://ingest.test",
        url_prefix=PREFIX,
        property_key=PREFIX,
        is_verified=True,
        authorisation_confirmed=True,
    )
    session.add(site)
    session.commit()
    return site


def _rows(day: date = DAY) -> list[DailyRow]:
    return [
        DailyRow(
            date=day, clicks=3, impressions=100, sum_top_position=8.5 * 100,
            page_url=f"{PREFIX}a", query="widget one", device="mobile",
        ),
        DailyRow(
            date=day, clicks=1, impressions=40, sum_top_position=14.0 * 40,
            page_url=f"{PREFIX}a", query="widget two", device="desktop",
        ),
        DailyRow(
            date=day, clicks=5, impressions=60, sum_top_position=3.0 * 60,
            page_url=f"{PREFIX}b", query="widget one", device="mobile",
        ),
    ]


# --------------------------------------------------------------- idempotency
def test_repeating_an_ingest_replaces_rather_than_accumulates(session, site):
    first = ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    assert first.rows_accepted == 3
    totals_first = session.execute(
        select(func.sum(SearchPageQueryDaily.impressions)).where(
            SearchPageQueryDaily.site_id == site.id
        )
    ).scalar_one()

    second = ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    session.commit()
    totals_second = session.execute(
        select(func.sum(SearchPageQueryDaily.impressions)).where(
            SearchPageQueryDaily.site_id == site.id
        )
    ).scalar_one()
    count = session.execute(
        select(func.count(SearchPageQueryDaily.id)).where(SearchPageQueryDaily.site_id == site.id)
    ).scalar_one()

    assert totals_second == totals_first, "re-ingesting a date must not double count"
    assert count == 3
    assert second.rows_replaced == 3


def test_three_identical_syncs_are_stable(session, site):
    for _ in range(3):
        ingest_page_query_daily(
            session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
        )
    session.commit()
    assert (
        session.execute(
            select(func.count(SearchPageQueryDaily.id)).where(SearchPageQueryDaily.site_id == site.id)
        ).scalar_one()
        == 3
    )


def test_revised_values_overwrite_the_previous_day(session, site):
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    revised = [
        DailyRow(
            date=DAY, clicks=10, impressions=500, sum_top_position=5.0 * 500,
            page_url=f"{PREFIX}a", query="widget one", device="mobile",
        )
    ]
    ingest_page_query_daily(
        session, site=site, rows=revised, source=DATA_SOURCE_GSC_API, import_id=None
    )
    session.commit()
    row = session.execute(
        select(SearchPageQueryDaily).where(
            SearchPageQueryDaily.site_id == site.id, SearchPageQueryDaily.query == "widget one",
            SearchPageQueryDaily.page_url == f"{PREFIX}a",
        )
    ).scalar_one()
    assert row.impressions == 500, "a backfilled revision must replace the old value"


def test_sources_are_stored_independently(session, site):
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_CSV, import_id=None
    )
    session.commit()
    by_source = dict(
        session.execute(
            select(SearchPageQueryDaily.source, func.count(SearchPageQueryDaily.id))
            .where(SearchPageQueryDaily.site_id == site.id)
            .group_by(SearchPageQueryDaily.source)
        ).all()
    )
    assert by_source == {DATA_SOURCE_GSC_API: 3, DATA_SOURCE_GSC_CSV: 3}


def test_duplicate_keys_within_one_payload_are_merged(session, site):
    rows = [
        DailyRow(date=DAY, clicks=1, impressions=10, sum_top_position=100.0, page_url=f"{PREFIX}a", query="q"),
        DailyRow(date=DAY, clicks=2, impressions=20, sum_top_position=200.0, page_url=f"{PREFIX}a", query="q"),
    ]
    report = ingest_page_query_daily(
        session, site=site, rows=rows, source=DATA_SOURCE_GSC_API, import_id=None
    )
    session.commit()
    assert report.rows_accepted == 1
    row = session.execute(select(SearchPageQueryDaily)).scalar_one()
    assert row.clicks == 3 and row.impressions == 30


# --------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "row,reason",
    [
        (DailyRow(date=DAY, clicks=5, impressions=1, sum_top_position=1.0, page_url=f"{PREFIX}a", query="q"), "implausible_metrics"),
        (DailyRow(date=DAY, clicks=-1, impressions=10, sum_top_position=1.0, page_url=f"{PREFIX}a", query="q"), "implausible_metrics"),
        (DailyRow(date=DAY, clicks=1, impressions=10, sum_top_position=1.0, page_url="not a url", query="q"), "invalid_page_url"),
        (DailyRow(date=DAY, clicks=1, impressions=10, sum_top_position=1.0, page_url=f"{PREFIX}a", query="   "), "missing_query"),
        (DailyRow(date=DAY, clicks=1, impressions=10, sum_top_position=1.0, page_url=f"{PREFIX}a", query="!!!"), "query_normalised_to_empty"),
    ],
)
def test_implausible_rows_are_rejected_with_a_reason(session, site, row, reason):
    report = ingest_page_query_daily(
        session, site=site, rows=[row], source=DATA_SOURCE_GSC_API, import_id=None
    )
    assert report.rows_accepted == 0
    assert reason in report.rejections


def test_site_daily_rejects_clicks_above_impressions(session, site):
    report = ingest_site_daily(
        session,
        site=site,
        rows=[DailyRow(date=DAY, clicks=50, impressions=10, sum_top_position=10.0)],
        source=DATA_SOURCE_GSC_API,
        import_id=None,
    )
    assert report.rows_accepted == 0
    assert "clicks_exceed_impressions" in report.rejections


# ------------------------------------------------------------------- grains
def test_grains_are_stored_separately_and_not_summed(session, site):
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    ingest_page_daily(
        session,
        site=site,
        rows=[
            DailyRow(date=DAY, clicks=4, impressions=140, sum_top_position=10.0 * 140, page_url=f"{PREFIX}a"),
            DailyRow(date=DAY, clicks=5, impressions=60, sum_top_position=3.0 * 60, page_url=f"{PREFIX}b"),
        ],
        source=DATA_SOURCE_GSC_API,
        import_id=None,
    )
    ingest_site_daily(
        session,
        site=site,
        rows=[DailyRow(date=DAY, clicks=9, impressions=210, sum_top_position=9.0 * 210)],
        source=DATA_SOURCE_GSC_API,
        import_id=None,
    )
    session.commit()

    query_total = session.execute(select(func.sum(SearchPageQueryDaily.impressions))).scalar_one()
    page_total = session.execute(select(func.sum(SearchPageDaily.impressions))).scalar_one()
    site_total = session.execute(select(func.sum(SearchSiteDaily.impressions))).scalar_one()
    assert query_total == 200
    assert page_total == 200
    assert site_total == 210, "site totals legitimately exceed query totals (anonymised queries)"


def test_query_coverage_note_is_recorded(session, site):
    report = ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    assert any("anonymised" in note for note in report.notes)


def test_position_is_stored_as_a_summable_quantity(session, site):
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    session.commit()
    rows = list(
        session.execute(
            select(SearchPageQueryDaily).where(SearchPageQueryDaily.page_url == f"{PREFIX}a")
        ).scalars()
    )
    impressions = sum(r.impressions for r in rows)
    sum_pos = sum(r.sum_top_position for r in rows)
    expected = (8.5 * 100 + 14.0 * 40) / 140
    assert weighted_position(sum_pos, impressions) == pytest.approx(expected)
    assert safe_ctr(sum(r.clicks for r in rows), impressions) == pytest.approx(4 / 140)


# ---------------------------------------------------------------- watermark
def test_watermark_tracks_the_ingested_range(session, site):
    days = [DAY + timedelta(days=offset) for offset in range(3)]
    update_watermark(
        session, site=site, source=DATA_SOURCE_GSC_API, ingested_dates=days, final_through=days[-1]
    )
    session.commit()
    coverage = coverage_for(session, site, DATA_SOURCE_GSC_API)
    assert coverage["earliest_date"] == days[0].isoformat()
    assert coverage["latest_date"] == days[-1].isoformat()
    assert coverage["has_data"] is True


def test_coverage_reports_no_data_before_any_sync(session, site):
    assert coverage_for(session, site, DATA_SOURCE_GSC_API) == {
        "source": DATA_SOURCE_GSC_API,
        "has_data": False,
    }


def test_pending_dates_skips_finalised_days_but_reconciles_the_tail(session, site):
    start, end = DAY, DAY + timedelta(days=9)
    rows = [
        DailyRow(date=start + timedelta(days=offset), clicks=1, impressions=10, sum_top_position=50.0)
        for offset in range(10)
    ]
    ingest_site_daily(
        session, site=site, rows=rows, source=DATA_SOURCE_GSC_API, import_id=None, final_through=end
    )
    session.commit()
    pending = pending_dates(
        session, site=site, source=DATA_SOURCE_GSC_API, start=start, end=end, reconcile_days=3
    )
    assert pending == [end - timedelta(days=2), end - timedelta(days=1), end]


def test_pending_dates_returns_everything_when_nothing_is_stored(session, site):
    start, end = DAY, DAY + timedelta(days=4)
    pending = pending_dates(
        session, site=site, source=DATA_SOURCE_GSC_API, start=start, end=end, reconcile_days=3
    )
    assert len(pending) == 5


def test_pages_are_linked_to_search_rows_after_a_crawl(session, site):
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_GSC_API, import_id=None
    )
    session.commit()
    assert all(
        row.page_id is None for row in session.execute(select(SearchPageQueryDaily)).scalars()
    )
    page = Page(
        workspace_id=site.workspace_id, site_id=site.id, url=f"{PREFIX}a", url_path="/a", status_code=200
    )
    session.add(page)
    session.commit()
    linked = link_pages_to_search_rows(session, site)
    session.commit()
    assert linked > 0
    rows = list(
        session.execute(
            select(SearchPageQueryDaily).where(SearchPageQueryDaily.page_url == f"{PREFIX}a")
        ).scalars()
    )
    assert all(row.page_id == page.id for row in rows)


# -------------------------------------------------------------- CSV import
DAILY_CSV = b"""date,page,query,device,country,clicks,impressions,position
2026-03-10,https://ingest.test/a,widget one,mobile,gbr,3,100,8.5
2026-03-10,https://ingest.test/a,widget two,desktop,gbr,1,40,14.0
2026-03-11,https://ingest.test/b,widget one,mobile,gbr,5,60,3.0
"""

GSC_DATES_CSV = b"""Date,Clicks,Impressions,CTR,Position
2026-03-10,120,3400,3.53%,12.4
2026-03-11,98,3100,3.16%,12.9
"""

GSC_QUERIES_CSV = b"""Top queries,Clicks,Impressions,CTR,Position
widget one,120,3400,3.53%,12.4
widget two,40,1800,2.22%,18.1
"""


def test_daily_schema_is_detected_as_page_query_grain():
    parsed = sniff_and_parse(DAILY_CSV, url_prefix=PREFIX, max_rows=1000)
    assert parsed.shape == "daily"
    assert parsed.grain == "page_query_daily"
    assert parsed.rows_accepted == 3
    assert parsed.period_start == date(2026, 3, 10)
    assert parsed.period_end == date(2026, 3, 11)
    assert len(parsed.preview) == 3


def test_search_console_dates_export_is_site_daily():
    parsed = sniff_and_parse(GSC_DATES_CSV, url_prefix=PREFIX, max_rows=1000)
    assert parsed.shape == "gsc_dates_export"
    assert parsed.grain == "site_daily"
    assert parsed.rows_accepted == 2


def test_query_export_without_dates_requires_an_explicit_period():
    with pytest.raises(CsvImportError) as excinfo:
        sniff_and_parse(GSC_QUERIES_CSV, url_prefix=PREFIX, max_rows=1000)
    assert "aggregate-period" in str(excinfo.value)


def test_aggregate_period_export_is_never_expanded_into_days():
    parsed = sniff_and_parse(
        GSC_QUERIES_CSV,
        url_prefix=PREFIX,
        max_rows=1000,
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
    )
    assert parsed.shape == "aggregate_period"
    assert parsed.grain == "aggregate_period"
    assert parsed.daily_rows == [], "no daily observations may be fabricated"
    assert len(parsed.aggregate_rows) == 2
    assert any("will not invent daily observations" in note for note in parsed.notes)


def test_ctr_from_the_file_is_ignored_and_recomputed():
    parsed = sniff_and_parse(
        GSC_QUERIES_CSV,
        url_prefix=PREFIX,
        max_rows=1000,
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
    )
    row = parsed.aggregate_rows[0]
    assert row.ctr == pytest.approx(120 / 3400)
    assert any("recomputed" in note for note in parsed.notes)


def test_pages_outside_the_property_scope_are_rejected():
    payload = DAILY_CSV + b"2026-03-10,https://elsewhere.test/x,widget one,mobile,gbr,1,10,5.0\n"
    parsed = sniff_and_parse(payload, url_prefix=PREFIX, max_rows=1000)
    assert parsed.rows_accepted == 3
    assert parsed.rejections["page_outside_property_scope"] == 1
    assert parsed.rejection_samples[0]["reason"] == "page_outside_property_scope"


def test_future_dates_are_rejected():
    payload = b"date,page,clicks,impressions,position\n2099-01-01,https://ingest.test/a,1,10,5.0\n"
    with pytest.raises(CsvImportError):
        sniff_and_parse(payload, url_prefix=PREFIX, max_rows=1000, max_date=date(2026, 3, 31))


def test_missing_metric_columns_are_a_clear_error():
    with pytest.raises(CsvImportError) as excinfo:
        sniff_and_parse(b"date,page\n2026-03-10,https://ingest.test/a\n", url_prefix=PREFIX, max_rows=10)
    assert "Clicks" in str(excinfo.value)


def test_empty_file_is_rejected():
    with pytest.raises(CsvImportError):
        sniff_and_parse(b"", url_prefix=PREFIX, max_rows=10)


def test_row_cap_is_enforced():
    rows = b"".join(
        f"2026-03-10,https://ingest.test/p{i},q{i},mobile,gbr,0,1,5.0\n".encode() for i in range(50)
    )
    header = b"date,page,query,device,country,clicks,impressions,position\n"
    with pytest.raises(CsvImportError) as excinfo:
        sniff_and_parse(header + rows, url_prefix=PREFIX, max_rows=10)
    assert "row import limit" in str(excinfo.value)


def test_date_and_query_without_a_page_is_refused():
    payload = b"date,query,clicks,impressions\n2026-03-10,widget,1,10\n"
    with pytest.raises(CsvImportError) as excinfo:
        sniff_and_parse(payload, url_prefix=PREFIX, max_rows=10)
    assert "attributed to a page" in str(excinfo.value)


def test_semicolon_delimited_and_bom_prefixed_files_are_handled():
    payload = "﻿Date;Clicks;Impressions;CTR;Position\n2026-03-10;5;100;5%;9.1\n".encode("utf-8")
    parsed = sniff_and_parse(payload, url_prefix=PREFIX, max_rows=10)
    assert parsed.rows_accepted == 1
    assert parsed.grain == "site_daily"


def test_thousands_separators_are_parsed():
    payload = b'Date,Clicks,Impressions\n2026-03-10,"1,234","56,789"\n'
    parsed = sniff_and_parse(payload, url_prefix=PREFIX, max_rows=10)
    assert parsed.daily_rows[0].clicks == 1234
    assert parsed.daily_rows[0].impressions == 56789


def test_importing_the_same_csv_twice_is_idempotent(session, site):
    parsed = sniff_and_parse(DAILY_CSV, url_prefix=PREFIX, max_rows=1000)
    for _ in range(2):
        ingest_page_query_daily(
            session, site=site, rows=parsed.daily_rows, source=DATA_SOURCE_GSC_CSV, import_id=None
        )
    session.commit()
    assert (
        session.execute(
            select(func.count(SearchPageQueryDaily.id)).where(
                SearchPageQueryDaily.source == DATA_SOURCE_GSC_CSV
            )
        ).scalar_one()
        == 3
    )


def test_fixture_source_is_distinct_from_live_sources(session, site):
    ingest_page_query_daily(
        session, site=site, rows=_rows(), source=DATA_SOURCE_FIXTURE, import_id=None
    )
    session.commit()
    sources = {
        row[0]
        for row in session.execute(select(SearchPageQueryDaily.source).distinct()).all()
    }
    assert sources == {DATA_SOURCE_FIXTURE}
