"""Aggregate real Search Console data over a date window.

Deliberately the same grain and the same weighting rule as Phase 3/4:
CTR = sum(clicks) / sum(impressions); average position is weighted by
impressions, never averaged unweighted across days. A window with zero
impressions returns ``ctr=None`` — never a fabricated 0.0 that would look
like a real, ice-cold CTR.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import SearchPageDaily


@dataclass(slots=True)
class WindowMetrics:
    start: date
    end: date
    clicks: int
    impressions: int
    sum_position: float

    @property
    def ctr(self) -> float | None:
        return (self.clicks / self.impressions) if self.impressions > 0 else None

    @property
    def avg_position(self) -> float | None:
        return (self.sum_position / self.impressions) if self.impressions > 0 else None

    def as_dict(self) -> dict[str, object]:
        return {
            "start": self.start.isoformat(), "end": self.end.isoformat(), "clicks": self.clicks,
            "impressions": self.impressions, "ctr": self.ctr, "avg_position": self.avg_position,
        }


def aggregate_window(session: Session, *, site_id: str, page_url: str, start: date, end: date) -> WindowMetrics:
    row = session.execute(
        select(
            func.coalesce(func.sum(SearchPageDaily.clicks), 0),
            func.coalesce(func.sum(SearchPageDaily.impressions), 0),
            func.coalesce(func.sum(SearchPageDaily.sum_top_position), 0.0),
        ).where(
            SearchPageDaily.site_id == site_id, SearchPageDaily.page_url == page_url,
            SearchPageDaily.date >= start, SearchPageDaily.date <= end,
        )
    ).one()
    clicks, impressions, sum_position = row
    return WindowMetrics(start=start, end=end, clicks=int(clicks), impressions=int(impressions), sum_position=float(sum_position))
