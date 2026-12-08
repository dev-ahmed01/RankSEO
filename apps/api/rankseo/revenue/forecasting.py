"""Phase 10.5: transparent, scenario-based forecasting.

No single point estimate, ever - three scenarios (conservative/baseline/
optimistic), each with its own stated assumptions and a confidence
label. "Insufficient data" is a real, displayed outcome
(``RevenueForecastSnapshot.scenarios == {}``), never a fabricated
number. No expected uplift percentage is invented here - the CTR-
improvement assumption each scenario uses is a documented, editable
input, not a claim about what this specific site will achieve.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import RevenueForecastSnapshot, SearchSiteDaily, Site

RULE_VERSION = "forecast-2026.01"
MIN_HISTORY_DAYS = 28

# Each scenario's CTR-improvement assumption over the trailing baseline,
# and the conversion rate assumption used if no real GA4/conversion data
# exists yet. These are documented, editable defaults - not predictions.
DEFAULT_SCENARIO_ASSUMPTIONS = {
    "conservative": {"ctr_uplift_pct": 0.05, "confidence": "low"},
    "baseline": {"ctr_uplift_pct": 0.15, "confidence": "medium"},
    "optimistic": {"ctr_uplift_pct": 0.30, "confidence": "low"},
}


@dataclass(slots=True)
class ScenarioResult:
    projected_clicks: float
    projected_conversions: float | None
    projected_revenue: float | None
    assumptions: dict
    confidence: str


def _recent_totals(session: Session, site: Site, days: int) -> tuple[int, int] | None:
    rows = session.execute(
        select(func.sum(SearchSiteDaily.clicks), func.sum(SearchSiteDaily.impressions), func.count(SearchSiteDaily.id))
        .where(SearchSiteDaily.site_id == site.id)
        .order_by(SearchSiteDaily.date.desc())
        .limit(days)
    ).first()
    if rows is None or not rows[2] or rows[2] < MIN_HISTORY_DAYS:
        return None
    return int(rows[0] or 0), int(rows[1] or 0)


def compute_forecast(
    session: Session, *, site: Site, conversion_rate: float | None = None,
    revenue_per_conversion: float | None = None, currency: str | None = None,
    custom_assumptions: dict | None = None,
) -> RevenueForecastSnapshot:
    totals = _recent_totals(session, site, MIN_HISTORY_DAYS)
    assumptions = {**DEFAULT_SCENARIO_ASSUMPTIONS, **(custom_assumptions or {})}

    scenarios: dict[str, dict] = {}
    is_provisional = totals is None
    if totals is not None:
        clicks, impressions = totals
        baseline_ctr = clicks / impressions if impressions > 0 else None
        for name, config in assumptions.items():
            uplift = float(config.get("ctr_uplift_pct", 0.0))
            confidence = config.get("confidence", "low")
            if baseline_ctr is None or impressions == 0:
                continue
            projected_ctr = baseline_ctr * (1 + uplift)
            projected_clicks = round(impressions * projected_ctr, 1)
            projected_conversions = round(projected_clicks * conversion_rate, 2) if conversion_rate else None
            projected_revenue = (
                round(projected_conversions * revenue_per_conversion, 2)
                if (projected_conversions is not None and revenue_per_conversion) else None
            )
            scenarios[name] = {
                "projected_clicks": projected_clicks,
                "projected_conversions": projected_conversions,
                "projected_revenue": projected_revenue,
                "currency": currency,
                "confidence": confidence,
                "ctr_uplift_pct": uplift,
                "baseline_ctr": round(baseline_ctr, 4),
                "baseline_window_days": MIN_HISTORY_DAYS,
            }

    snapshot = RevenueForecastSnapshot(
        workspace_id=site.workspace_id, site_id=site.id,
        is_provisional=is_provisional or not scenarios,
        coverage={
            "history_days_available": totals[1] if totals else 0,
            "min_history_days_required": MIN_HISTORY_DAYS,
            "has_conversion_rate": conversion_rate is not None,
        },
        scenarios=scenarios,
        assumptions=assumptions,
        rule_version=RULE_VERSION,
        created_at=utcnow(),
    )
    session.add(snapshot)
    session.flush()
    return snapshot
