"""Correct aggregation of search performance metrics.

Rules enforced here, and nowhere bypassed:

* ``CTR = sum(clicks) / sum(impressions)``. CTRs are never averaged.
* average position is impression-weighted within one matching grain:
  ``sum(position_i * impressions_i) / sum(impressions_i)``.
* a zero or missing denominator yields ``None``, never ``0``; ``None`` means
  "not available", which the UI must render differently from zero.
* grains are never mixed. Adding page+query rows to page rows would double count
  and is rejected by :func:`assert_same_grain`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

GRAIN_SITE_DAILY = "site_daily"
GRAIN_PAGE_DAILY = "page_daily"
GRAIN_PAGE_QUERY_DAILY = "page_query_daily"
GRAIN_AGGREGATE_PERIOD = "aggregate_period"
GRAINS = (GRAIN_SITE_DAILY, GRAIN_PAGE_DAILY, GRAIN_PAGE_QUERY_DAILY, GRAIN_AGGREGATE_PERIOD)


class GrainMismatchError(ValueError):
    pass


def assert_same_grain(grains: Iterable[str]) -> str:
    distinct = {g for g in grains}
    if not distinct:
        raise GrainMismatchError("No grain supplied")
    if len(distinct) > 1:
        raise GrainMismatchError(
            f"Refusing to aggregate incompatible grains: {sorted(distinct)}"
        )
    grain = distinct.pop()
    if grain not in GRAINS:
        raise GrainMismatchError(f"Unknown grain: {grain}")
    return grain


def safe_ctr(clicks: float | int | None, impressions: float | int | None) -> float | None:
    """clicks / impressions, or None when the denominator is unusable."""
    if impressions is None or clicks is None:
        return None
    impressions = float(impressions)
    if impressions <= 0:
        return None
    return float(clicks) / impressions


def weighted_position(sum_top_position: float | None, impressions: float | int | None) -> float | None:
    """Impression-weighted average position, or None without a denominator."""
    if sum_top_position is None or impressions is None:
        return None
    impressions = float(impressions)
    if impressions <= 0:
        return None
    value = float(sum_top_position) / impressions
    return value if value > 0 else None


def pct_change(current: float | None, prior: float | None) -> float | None:
    """Relative change as a fraction. None when the base is zero or missing."""
    if current is None or prior is None:
        return None
    if prior == 0:
        return None
    return (float(current) - float(prior)) / abs(float(prior))


def pp_change(current: float | None, prior: float | None) -> float | None:
    """Absolute change in percentage points for two rates."""
    if current is None or prior is None:
        return None
    return (float(current) - float(prior)) * 100.0


@dataclass(slots=True)
class MetricTotals:
    clicks: int = 0
    impressions: int = 0
    sum_top_position: float = 0.0
    grain: str = GRAIN_SITE_DAILY
    row_count: int = 0
    dates: set[date] = field(default_factory=set)

    def add(self, *, clicks: int, impressions: int, sum_top_position: float, on: date | None = None) -> None:
        self.clicks += int(clicks or 0)
        self.impressions += int(impressions or 0)
        self.sum_top_position += float(sum_top_position or 0.0)
        self.row_count += 1
        if on is not None:
            self.dates.add(on)

    @property
    def ctr(self) -> float | None:
        return safe_ctr(self.clicks, self.impressions)

    @property
    def avg_position(self) -> float | None:
        return weighted_position(self.sum_top_position, self.impressions)

    @property
    def days_covered(self) -> int:
        return len(self.dates)

    def as_dict(self) -> dict[str, object]:
        return {
            "clicks": self.clicks,
            "impressions": self.impressions,
            "ctr": self.ctr,
            "avg_position": self.avg_position,
            "grain": self.grain,
            "row_count": self.row_count,
            "days_covered": self.days_covered,
        }


def totals_from_rows(rows: Sequence[object], *, grain: str) -> MetricTotals:
    """Aggregate ORM rows or tuples exposing clicks/impressions/sum_top_position."""
    totals = MetricTotals(grain=grain)
    for row in rows:
        totals.add(
            clicks=getattr(row, "clicks", 0) or 0,
            impressions=getattr(row, "impressions", 0) or 0,
            sum_top_position=getattr(row, "sum_top_position", 0.0) or 0.0,
            on=getattr(row, "date", None),
        )
    return totals


# ------------------------------------------------------------------- windows
@dataclass(frozen=True, slots=True)
class ComparisonWindows:
    """Two complete, equal-length, non-overlapping windows."""

    current_start: date
    current_end: date
    prior_start: date
    prior_end: date
    days: int
    final_through: date
    is_complete: bool
    note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "current_start": self.current_start.isoformat(),
            "current_end": self.current_end.isoformat(),
            "prior_start": self.prior_start.isoformat(),
            "prior_end": self.prior_end.isoformat(),
            "days": self.days,
            "final_through": self.final_through.isoformat(),
            "is_complete": self.is_complete,
            "note": self.note,
        }


def build_comparison_windows(
    *,
    final_through: date,
    days: int = 28,
    reference_end: date | None = None,
) -> ComparisonWindows:
    """Build ``current`` and ``prior`` windows that both end on settled data.

    ``final_through`` is the last date considered final (Search Console
    backfills recent days). Incomplete trailing days are excluded entirely
    rather than compared against complete ones.
    """
    days = max(1, int(days))
    end = min(reference_end or final_through, final_through)
    current_start = end - timedelta(days=days - 1)
    prior_end = current_start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=days - 1)
    return ComparisonWindows(
        current_start=current_start,
        current_end=end,
        prior_start=prior_start,
        prior_end=prior_end,
        days=days,
        final_through=final_through,
        is_complete=True,
        note=(
            f"Both windows are {days} complete days ending on or before {final_through.isoformat()}, "
            "the last date treated as final."
        ),
    )


# --------------------------------------------------------- position baselines
# Buckets are deliberately coarse: CTR varies hugely between position 1 and 3.
POSITION_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("1-1", 0.0, 1.5),
    ("2-3", 1.5, 3.5),
    ("4-5", 3.5, 5.5),
    ("6-10", 5.5, 10.5),
    ("11-20", 10.5, 20.5),
    ("21-50", 20.5, 50.5),
    ("51+", 50.5, float("inf")),
)


def position_bucket(position: float | None) -> str | None:
    if position is None or position <= 0:
        return None
    for label, low, high in POSITION_BUCKETS:
        if low <= position < high:
            return label
    return "51+"


def bucket_key(*, position: float | None, device: str = "all", branded: bool | None = None) -> str | None:
    """Cohort key for CTR baselines: position bucket x device x brand status."""
    bucket = position_bucket(position)
    if bucket is None:
        return None
    brand = "brand" if branded else ("nonbrand" if branded is False else "unknown")
    return f"{bucket}|{(device or 'all').lower()}|{brand}"
