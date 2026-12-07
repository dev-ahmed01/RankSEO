"""Phase 10.4: commercial opportunity prioritisation.

Follows the exact same pattern Batch 2.1 established for wiring the
learning engine into Phase 4 (see
``experiments/learning.py::strategy_ranking_adjustment``): a bounded,
confidence-gated ADJUSTMENT applied after the existing Phase 3 score is
already computed, never a replacement for it, and never applied to an
excluded opportunity - ``Opportunity.is_excluded`` is checked first and
the function returns a zero adjustment immediately if so. A site with no
conversion/GA4 data gets a zero adjustment on every opportunity - neutral
default, never fabricated commercial evidence.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ConversionEvent, Ga4PageDaily, Opportunity

MAX_COMMERCIAL_ADJUSTMENT = 8.0
MIN_SESSIONS_FOR_EVIDENCE = 20


@dataclass(slots=True)
class CommercialAdjustment:
    adjustment: float
    confidence: str
    reason: str
    evidence: dict


def commercial_adjustment_for(session: Session, *, opportunity: Opportunity) -> CommercialAdjustment:
    if opportunity.is_excluded or not opportunity.page_id:
        return CommercialAdjustment(0.0, "not_applicable", "excluded_or_no_page", {})

    totals = session.execute(
        select(func.sum(Ga4PageDaily.organic_sessions), func.sum(Ga4PageDaily.conversions), func.sum(Ga4PageDaily.revenue))
        .where(Ga4PageDaily.site_id == opportunity.site_id, Ga4PageDaily.page_id == opportunity.page_id)
    ).first()
    sessions = int((totals[0] if totals else 0) or 0)
    conversions = int((totals[1] if totals else 0) or 0)
    revenue = float((totals[2] if totals else 0.0) or 0.0)

    qualified = session.execute(
        select(func.count(ConversionEvent.id)).where(
            ConversionEvent.site_id == opportunity.site_id, ConversionEvent.page_id == opportunity.page_id,
            ConversionEvent.is_qualified.is_(True),
        )
    ).scalar_one()

    if sessions < MIN_SESSIONS_FOR_EVIDENCE:
        return CommercialAdjustment(0.0, "insufficient_evidence", f"only {sessions} organic sessions observed", {"sessions": sessions})

    conversion_rate = conversions / sessions if sessions else 0.0
    # Bounded, documented formula: reward a genuinely converting page
    # with real qualified leads/revenue, capped so it can never dominate
    # the underlying Phase 3 relevance/demand/intent score.
    signal = min(1.0, conversion_rate * 10) * 0.5 + min(1.0, qualified / 10) * 0.3 + min(1.0, revenue / 1000) * 0.2
    adjustment = round(signal * MAX_COMMERCIAL_ADJUSTMENT, 2)
    confidence = "high" if sessions >= 200 else "medium"
    return CommercialAdjustment(
        adjustment=adjustment, confidence=confidence,
        reason=f"{sessions} organic sessions, {conversions} conversions ({qualified} qualified), ${revenue:.0f} revenue observed",
        evidence={"sessions": sessions, "conversions": conversions, "qualified_conversions": int(qualified), "revenue": revenue, "conversion_rate": round(conversion_rate, 4)},
    )


def apply_commercial_adjustment(session: Session, *, opportunity: Opportunity) -> CommercialAdjustment:
    """Mutates the opportunity's score_components with a commercial_evidence
    block and nudges score/score_display within the bounded cap - never
    called automatically by Phase 3's own run (which must stay reusable
    for sites with no GA4/conversion data at all); call this explicitly
    once conversion data exists."""
    result = commercial_adjustment_for(session, opportunity=opportunity)
    opportunity.score_components = {
        **(opportunity.score_components or {}),
        "commercial_evidence": {
            "adjustment": result.adjustment, "confidence": result.confidence,
            "reason": result.reason, **result.evidence,
        },
    }
    if result.adjustment and opportunity.score is not None:
        opportunity.score = round(min(100.0, opportunity.score + result.adjustment), 2)
        opportunity.score_display = round(opportunity.score)
    session.flush()
    return result
