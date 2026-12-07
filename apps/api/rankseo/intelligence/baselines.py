"""Site-specific CTR baselines by position / device / brand cohort.

Baselines come from the site's *own* data, never from an industry table: CTR at
position 5 differs wildly between a brand term and a generic one, and between
sites. Each cohort reports its sample size; a cohort with too small a sample
falls back up a hierarchy and finally to "insufficient evidence" rather than
inventing a number.

Smoothing: cohort CTR is an empirical-Bayes shrink toward the site mean,

    ctr = (clicks + m * site_ctr) / (impressions + m)

with ``m = SMOOTHING_IMPRESSIONS``. With a large sample the prior is
irrelevant; with a tiny one the estimate stays near the site average instead of
swinging to 0% or 100%.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..metrics import bucket_key, position_bucket, safe_ctr

SMOOTHING_IMPRESSIONS = 1000.0
MIN_COHORT_IMPRESSIONS = 500
MIN_COHORT_ROWS = 5


@dataclass(slots=True)
class CohortStat:
    key: str
    clicks: int = 0
    impressions: int = 0
    rows: int = 0

    @property
    def raw_ctr(self) -> float | None:
        return safe_ctr(self.clicks, self.impressions)


@dataclass(slots=True)
class BaselineTable:
    site_clicks: int = 0
    site_impressions: int = 0
    cohorts: dict[str, CohortStat] = field(default_factory=dict)
    position_only: dict[str, CohortStat] = field(default_factory=dict)
    window: dict[str, Any] = field(default_factory=dict)

    @property
    def site_ctr(self) -> float | None:
        return safe_ctr(self.site_clicks, self.site_impressions)

    def observe(
        self,
        *,
        position: float | None,
        device: str,
        branded: bool | None,
        clicks: int,
        impressions: int,
    ) -> None:
        self.site_clicks += clicks
        self.site_impressions += impressions
        bucket = position_bucket(position)
        if bucket is None:
            return
        full_key = bucket_key(position=position, device=device, branded=branded)
        if full_key:
            stat = self.cohorts.setdefault(full_key, CohortStat(full_key))
            stat.clicks += clicks
            stat.impressions += impressions
            stat.rows += 1
        bucket_stat = self.position_only.setdefault(bucket, CohortStat(bucket))
        bucket_stat.clicks += clicks
        bucket_stat.impressions += impressions
        bucket_stat.rows += 1

    def lookup(
        self, *, position: float | None, device: str = "all", branded: bool | None = None
    ) -> BaselineEstimate:
        """Resolve a baseline, falling back through progressively coarser cohorts."""
        bucket = position_bucket(position)
        if bucket is None:
            return BaselineEstimate(None, 0, "no_position", "Average position unavailable.")

        site_ctr = self.site_ctr
        full_key = bucket_key(position=position, device=device, branded=branded)
        candidates: list[tuple[str, CohortStat | None, str]] = []
        if full_key:
            candidates.append((full_key, self.cohorts.get(full_key), "position_device_brand"))
        relaxed = bucket_key(position=position, device="all", branded=branded)
        if relaxed and relaxed != full_key:
            candidates.append((relaxed, self.cohorts.get(relaxed), "position_brand"))
        candidates.append((bucket, self.position_only.get(bucket), "position_only"))

        for key, stat, level in candidates:
            if stat is None:
                continue
            if stat.impressions >= MIN_COHORT_IMPRESSIONS and stat.rows >= MIN_COHORT_ROWS:
                estimate = _smooth(stat, site_ctr)
                return BaselineEstimate(
                    ctr=estimate,
                    sample=stat.impressions,
                    level=level,
                    note=(
                        f"Site cohort '{key}': {stat.impressions:,} impressions across {stat.rows:,} rows, "
                        f"smoothed toward the site CTR with m={SMOOTHING_IMPRESSIONS:.0f}."
                    ),
                    raw_ctr=stat.raw_ctr,
                    rows=stat.rows,
                )
        return BaselineEstimate(
            None,
            0,
            "insufficient_evidence",
            (
                f"No cohort for position bucket '{bucket}' reached {MIN_COHORT_IMPRESSIONS:,} impressions "
                f"and {MIN_COHORT_ROWS} rows; no CTR baseline is claimed."
            ),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "site_clicks": self.site_clicks,
            "site_impressions": self.site_impressions,
            "site_ctr": self.site_ctr,
            "smoothing_impressions": SMOOTHING_IMPRESSIONS,
            "min_cohort_impressions": MIN_COHORT_IMPRESSIONS,
            "min_cohort_rows": MIN_COHORT_ROWS,
            "window": self.window,
            "cohorts": {
                key: {
                    "clicks": stat.clicks,
                    "impressions": stat.impressions,
                    "rows": stat.rows,
                    "raw_ctr": stat.raw_ctr,
                    "smoothed_ctr": _smooth(stat, self.site_ctr),
                    "sufficient": stat.impressions >= MIN_COHORT_IMPRESSIONS and stat.rows >= MIN_COHORT_ROWS,
                }
                for key, stat in sorted(self.cohorts.items())
            },
            "position_buckets": {
                key: {
                    "clicks": stat.clicks,
                    "impressions": stat.impressions,
                    "rows": stat.rows,
                    "raw_ctr": stat.raw_ctr,
                    "smoothed_ctr": _smooth(stat, self.site_ctr),
                    "sufficient": stat.impressions >= MIN_COHORT_IMPRESSIONS and stat.rows >= MIN_COHORT_ROWS,
                }
                for key, stat in sorted(self.position_only.items())
            },
        }


@dataclass(slots=True)
class BaselineEstimate:
    ctr: float | None
    sample: int
    level: str
    note: str
    raw_ctr: float | None = None
    rows: int = 0

    @property
    def available(self) -> bool:
        return self.ctr is not None and self.sample > 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ctr": self.ctr,
            "sample_impressions": self.sample,
            "rows": self.rows,
            "cohort_level": self.level,
            "note": self.note,
            "raw_ctr": self.raw_ctr,
        }


def _smooth(stat: CohortStat, site_ctr: float | None) -> float | None:
    if stat.impressions <= 0:
        return None
    prior = site_ctr if site_ctr is not None else 0.0
    return (stat.clicks + SMOOTHING_IMPRESSIONS * prior) / (stat.impressions + SMOOTHING_IMPRESSIONS)


def incremental_clicks_estimate(
    *, impressions: int | None, baseline_ctr: float | None, actual_ctr: float | None
) -> float | None:
    """Conservative headroom estimate, not a forecast.

        impressions * max(0, baseline_ctr - actual_ctr)

    Returns ``None`` when any input is missing, so the UI can say "not estimated"
    rather than show a confident zero.
    """
    if impressions is None or baseline_ctr is None or actual_ctr is None:
        return None
    if impressions <= 0:
        return None
    gap = baseline_ctr - actual_ctr
    if gap <= 0:
        return 0.0
    return round(float(impressions) * gap, 2)
