"""Phase 9.3: competitive opportunity detection.

A competitor's page existing is evidence that the *topic* exists, never
evidence that the page ranks, converts, or generates any traffic at all
- CLAUDE.md is explicit about this, so every opportunity created here
carries ``confidence="low"`` and an explanation saying exactly that.
Hard business exclusions are checked before anything else: a competitor
covering an excluded market is not an opportunity, it is irrelevant.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..intelligence.normalise import token_set
from ..intelligence.relevance import BusinessFacts, check_exclusions
from ..models import OPP_NEW, CompetitorDomain, CompetitorPageSnapshot, Opportunity, Page, Site

TYPE_COMPETITIVE_GAP = "competitive_gap"
RULE_VERSION = "competitive-2026.01"
MIN_MISSING_TERMS = 3
STOP_SHORT_LEN = 2


@dataclass(slots=True)
class CompetitiveOutcome:
    created: int
    updated: int
    skipped_excluded: int


def _own_site_tokens(session: Session, site: Site, limit: int = 1000) -> frozenset[str]:
    pages = session.execute(
        select(Page.title, Page.h1).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.status_code == 200).limit(limit)
    ).all()
    blob = " ".join(f"{t or ''} {h or ''}" for t, h in pages)
    return token_set(blob)


def _latest_snapshots(session: Session, competitor: CompetitorDomain) -> list[CompetitorPageSnapshot]:
    rows = session.execute(
        select(CompetitorPageSnapshot)
        .where(CompetitorPageSnapshot.competitor_id == competitor.id, CompetitorPageSnapshot.status_code == 200)
        .order_by(CompetitorPageSnapshot.fetched_at.desc())
    ).scalars()
    latest: dict[str, CompetitorPageSnapshot] = {}
    for row in rows:
        latest.setdefault(row.url, row)
    return list(latest.values())


def detect_competitive_gaps(session: Session, *, site: Site, competitor: CompetitorDomain) -> CompetitiveOutcome:
    facts = BusinessFacts.from_profile(site.business_profile)
    own_tokens = _own_site_tokens(session, site)
    snapshots = _latest_snapshots(session, competitor)

    created = updated = skipped_excluded = 0
    now = utcnow()
    for snapshot in snapshots:
        heading_values = [v for values in (snapshot.headings or {}).values() for v in values]
        candidate_tokens = token_set(" ".join([snapshot.title or "", *heading_values]))
        missing = sorted(t for t in candidate_tokens if t not in own_tokens and len(t) > STOP_SHORT_LEN)
        if len(missing) < MIN_MISSING_TERMS:
            continue

        exclusion = check_exclusions(" ".join(missing), facts)
        if exclusion.is_excluded:
            skipped_excluded += 1
            continue

        dedupe_key = f"{TYPE_COMPETITIVE_GAP}:{competitor.id}:{snapshot.url}"
        existing = session.execute(
            select(Opportunity).where(Opportunity.site_id == site.id, Opportunity.dedupe_key == dedupe_key)
        ).scalar_one_or_none()
        is_new = existing is None
        opp = existing or Opportunity(
            workspace_id=site.workspace_id, site_id=site.id, dedupe_key=dedupe_key, type=TYPE_COMPETITIVE_GAP, status=OPP_NEW,
        )
        opp.kind = "opportunity"
        opp.title = f"{competitor.name} covers topics this site may not: {', '.join(missing[:4])}"[:300]
        opp.recommended_action = "content_review"
        opp.recommendation_detail = (
            "A competitor's public page existing is not evidence it ranks, converts, or drives any traffic - "
            "treat this as a lead for manual research, not a confirmed opportunity."
        )
        opp.reason_codes = ["competitor_topic_coverage"]
        opp.explanation = (
            f"{competitor.name} ({competitor.domain}) has a public page ('{snapshot.title}') covering terms "
            f"not found anywhere on this site's own pages: {', '.join(missing[:8])}."
        )
        opp.score = None
        opp.score_display = None
        opp.score_components = {"missing_terms": missing[:20], "competitor_url": snapshot.url}
        opp.is_provisional = True
        opp.confidence = "low"
        opp.requires_review = True
        opp.rule_version = RULE_VERSION
        opp.last_evaluated_at = now
        if is_new:
            session.add(opp)
            created += 1
        else:
            updated += 1
    session.flush()
    return CompetitiveOutcome(created=created, updated=updated, skipped_excluded=skipped_excluded)
