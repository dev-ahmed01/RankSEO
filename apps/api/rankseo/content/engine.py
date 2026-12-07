"""Phase 8 orchestrator: runs content gap detection, content decay
classification, and internal linking recommendations as one job, so the
cron-driven scheduler (Phase 7's pattern, Phase 1's architecture) has a
single entry point - mirrors ``intelligence/opportunities.py``'s
``run_opportunity_detection`` as the equivalent for Phase 3.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import Site
from .decay import DecayOutcome, run_content_decay_detection
from .gaps import GapOutcome, detect_content_gaps
from .linking import LinkOutcome, detect_internal_link_opportunities


@dataclass(slots=True)
class ContentIntelligenceOutcome:
    gaps: GapOutcome
    decay: DecayOutcome
    linking: LinkOutcome


def run_content_intelligence(session: Session, *, site: Site, trigger: str = "manual") -> ContentIntelligenceOutcome:
    gaps = detect_content_gaps(session, site=site, trigger=trigger)
    decay = run_content_decay_detection(session, site=site, final_through=utcnow().date(), trigger=trigger)
    linking = detect_internal_link_opportunities(session, site=site, trigger=trigger)
    return ContentIntelligenceOutcome(gaps=gaps, decay=decay, linking=linking)
