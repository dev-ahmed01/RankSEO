"""Metric aggregation rules: CTR, impression-weighted position, windows, grains."""

from __future__ import annotations

from datetime import date

import pytest

from rankseo.metrics import (
    GRAIN_PAGE_DAILY,
    GRAIN_PAGE_QUERY_DAILY,
    GrainMismatchError,
    MetricTotals,
    assert_same_grain,
    bucket_key,
    build_comparison_windows,
    pct_change,
    position_bucket,
    pp_change,
    safe_ctr,
    weighted_position,
)


# ----------------------------------------------------------------------- CTR
def test_ctr_is_summed_clicks_over_summed_impressions():
    assert safe_ctr(10, 100) == 0.1
    assert safe_ctr(0, 100) == 0.0


@pytest.mark.parametrize("impressions", [0, None, -5])
def test_ctr_is_none_without_a_usable_denominator(impressions):
    assert safe_ctr(5, impressions) is None


def test_ctr_never_averages_rates():
    """A row with 1/1 and a row with 0/999 is 0.1%, not 50%."""
    totals = MetricTotals()
    totals.add(clicks=1, impressions=1, sum_top_position=5.0)
    totals.add(clicks=0, impressions=999, sum_top_position=4995.0)
    naive_average = (1.0 + 0.0) / 2
    assert totals.ctr == pytest.approx(1 / 1000)
    assert totals.ctr != naive_average


# ------------------------------------------------------------------ position
def test_position_is_impression_weighted():
    """Position 1 on 1 impression and position 50 on 999 is ~49.95, not 25.5."""
    totals = MetricTotals()
    totals.add(clicks=1, impressions=1, sum_top_position=1.0 * 1)
    totals.add(clicks=0, impressions=999, sum_top_position=50.0 * 999)
    unweighted_mean = (1.0 + 50.0) / 2
    assert totals.avg_position == pytest.approx((1 + 49950) / 1000)
    assert totals.avg_position != unweighted_mean


@pytest.mark.parametrize("impressions", [0, None])
def test_position_is_none_without_impressions(impressions):
    assert weighted_position(100.0, impressions) is None


def test_position_none_when_sum_missing():
    assert weighted_position(None, 100) is None


def test_zero_position_sum_yields_none_not_zero():
    """A position of 0 is impossible, so it reads as 'no data'."""
    assert weighted_position(0.0, 100) is None


# -------------------------------------------------------------------- changes
def test_relative_change():
    assert pct_change(110, 100) == pytest.approx(0.1)
    assert pct_change(90, 100) == pytest.approx(-0.1)


@pytest.mark.parametrize("prior", [0, None])
def test_relative_change_none_on_zero_base(prior):
    assert pct_change(50, prior) is None


def test_percentage_point_change_for_rates():
    assert pp_change(0.05, 0.03) == pytest.approx(2.0)
    assert pp_change(None, 0.03) is None


# -------------------------------------------------------------------- grains
def test_mixing_grains_is_refused():
    with pytest.raises(GrainMismatchError):
        assert_same_grain([GRAIN_PAGE_DAILY, GRAIN_PAGE_QUERY_DAILY])
    assert assert_same_grain([GRAIN_PAGE_DAILY, GRAIN_PAGE_DAILY]) == GRAIN_PAGE_DAILY


def test_unknown_grain_is_refused():
    with pytest.raises(GrainMismatchError):
        assert_same_grain(["something_else"])


# ------------------------------------------------------------------- windows
def test_windows_are_complete_equal_length_and_adjacent():
    windows = build_comparison_windows(final_through=date(2026, 3, 31), days=28)
    assert windows.current_end == date(2026, 3, 31)
    assert windows.current_start == date(2026, 3, 4)
    assert windows.prior_end == date(2026, 3, 3)
    assert windows.prior_start == date(2026, 2, 4)
    current_len = (windows.current_end - windows.current_start).days + 1
    prior_len = (windows.prior_end - windows.prior_start).days + 1
    assert current_len == prior_len == 28
    assert windows.prior_end < windows.current_start, "windows must not overlap"


def test_windows_never_extend_past_final_data():
    """An incomplete trailing period is excluded entirely, never compared."""
    windows = build_comparison_windows(
        final_through=date(2026, 3, 20), days=28, reference_end=date(2026, 3, 31)
    )
    assert windows.current_end == date(2026, 3, 20)


def test_window_note_explains_the_boundary():
    windows = build_comparison_windows(final_through=date(2026, 3, 31), days=28)
    assert "complete days" in windows.note
    assert "2026-03-31" in windows.note


# ------------------------------------------------------------------- cohorts
@pytest.mark.parametrize(
    "position,expected",
    [
        (1.0, "1-1"), (1.4, "1-1"), (1.6, "2-3"), (3.0, "2-3"), (4.0, "4-5"),
        (7.0, "6-10"), (15.0, "11-20"), (30.0, "21-50"), (90.0, "51+"),
    ],
)
def test_position_buckets(position, expected):
    assert position_bucket(position) == expected


@pytest.mark.parametrize("position", [None, 0, -1])
def test_no_bucket_without_a_position(position):
    assert position_bucket(position) is None


def test_cohort_key_includes_device_and_brand_status():
    assert bucket_key(position=9.0, device="mobile", branded=False) == "6-10|mobile|nonbrand"
    assert bucket_key(position=9.0, device="MOBILE", branded=True) == "6-10|mobile|brand"
    assert bucket_key(position=9.0, device="all", branded=None) == "6-10|all|unknown"
    assert bucket_key(position=None, device="all") is None
