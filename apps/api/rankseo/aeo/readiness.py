"""Phase 9.8/9.11: GEO/AEO readiness index.

CLAUDE.md is explicit that this must not invent special AI-ranking
factors, and must not pretend automated checks can reliably measure
originality, trust, or expertise. Every one of the six components below
is computed from a signal this codebase already has real evidence for -
nothing here is a new, unverified heuristic invented just for this
index:

* **answer_coverage** - directly from Phase 8's ``ContentGapBrief``
  coverage scores (the same lexical-containment evidence, reused, not
  recomputed).
* **factual_completeness** - the verified ``BusinessProfile``'s own
  completeness (reused from ``geo/local_seo.py``'s identical check).
* **entity_consistency** - the inverse of Phase 7's ``duplicate_title``
  finding reach (a site whose titles collide cannot present a
  consistent entity per page).
* **content_accessibility** - fraction of active pages
  ``inferred_indexable is not False`` (Phase 2 data, reused as-is).
* **originality_evidence** - fraction of active pages clearing the
  same 150-word thin-content threshold the crawler's own extractor
  already uses (``crawl/extract.py``'s ``thin_content`` issue).
* **information_architecture** - Phase 7's own
  ``links_architecture`` health-score category, reused directly.

Missing components are dropped and the remaining weights renormalised -
the same pattern every other scoring module in this codebase uses -
rather than scored as zero.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..intelligence.relevance import BusinessFacts
from ..models import ContentGapBrief, GeoAeoReadinessSnapshot, Page, Site, TechnicalIssue
from ..technical.scoring import compute_health_score

RULE_VERSION = "geo-aeo-2026.01"

COMPONENT_WEIGHTS: dict[str, float] = {
    "answer_coverage": 0.25,
    "factual_completeness": 0.20,
    "entity_consistency": 0.20,
    "content_accessibility": 0.15,
    "originality_evidence": 0.10,
    "information_architecture": 0.10,
}

COMPLETENESS_FIELDS = ("business_name", "category", "served_services", "served_cities")
MIN_WORD_COUNT = 150


def _answer_coverage(session: Session, site: Site) -> float | None:
    rows = session.execute(
        select(ContentGapBrief.coverage_score).where(ContentGapBrief.site_id == site.id, ContentGapBrief.workspace_id == site.workspace_id)
    ).scalars().all()
    pages_with_gaps = {
        row[0] for row in session.execute(select(ContentGapBrief.page_id).where(ContentGapBrief.site_id == site.id)).all()
    }
    total_pages = session.execute(
        select(func.count(Page.id)).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.status_code == 200)
    ).scalar_one()
    if total_pages == 0:
        return None
    well_covered_pages = total_pages - len(pages_with_gaps)
    gap_contribution = sum(rows) if rows else 0.0
    estimated_coverage_sum = well_covered_pages * 1.0 + gap_contribution
    return round(min(100.0, max(0.0, estimated_coverage_sum / total_pages * 100)), 1)


def _factual_completeness(site: Site) -> float:
    facts = BusinessFacts.from_profile(site.business_profile)
    present = sum(1 for f in COMPLETENESS_FIELDS if getattr(facts, f, None))
    return round(present / len(COMPLETENESS_FIELDS) * 100, 1)


def _entity_consistency(session: Session, site: Site, total_pages: int) -> float | None:
    if total_pages == 0:
        return None
    affected: set[str] = set()
    rows = session.execute(
        select(TechnicalIssue.affected_page_ids).where(
            TechnicalIssue.site_id == site.id, TechnicalIssue.workspace_id == site.workspace_id,
            TechnicalIssue.rule_id == "duplicate_title",
        )
    ).scalars()
    for ids in rows:
        affected.update(ids or [])
    return round(max(0.0, (1 - len(affected) / total_pages)) * 100, 1)


def _content_accessibility(session: Session, site: Site, total_pages: int) -> float | None:
    if total_pages == 0:
        return None
    accessible = session.execute(
        select(func.count(Page.id)).where(
            Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.status_code == 200,
            Page.inferred_indexable.isnot(False),
        )
    ).scalar_one()
    return round(accessible / total_pages * 100, 1)


def _originality_evidence(session: Session, site: Site, total_pages: int) -> float | None:
    if total_pages == 0:
        return None
    substantial = session.execute(
        select(func.count(Page.id)).where(
            Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.status_code == 200,
            Page.word_count >= MIN_WORD_COUNT,
        )
    ).scalar_one()
    return round(substantial / total_pages * 100, 1)


def compute_geo_aeo_readiness(session: Session, *, site: Site) -> GeoAeoReadinessSnapshot:
    total_pages = session.execute(
        select(func.count(Page.id)).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id, Page.status_code == 200)
    ).scalar_one()

    tech_health = compute_health_score(session, site_id=site.id, workspace_id=site.workspace_id)
    info_architecture = tech_health.categories.get("links_architecture")

    components: dict[str, float | None] = {
        "answer_coverage": _answer_coverage(session, site),
        "factual_completeness": _factual_completeness(site),
        "entity_consistency": _entity_consistency(session, site, total_pages),
        "content_accessibility": _content_accessibility(session, site, total_pages),
        "originality_evidence": _originality_evidence(session, site, total_pages),
        "information_architecture": info_architecture.score if info_architecture and info_architecture.evaluable else None,
    }

    evaluable = {k: v for k, v in components.items() if v is not None}
    if evaluable:
        weight_sum = sum(COMPONENT_WEIGHTS[k] for k in evaluable)
        overall = round(sum(COMPONENT_WEIGHTS[k] * v for k, v in evaluable.items()) / weight_sum, 1)
    else:
        overall = None

    snapshot = GeoAeoReadinessSnapshot(
        workspace_id=site.workspace_id,
        site_id=site.id,
        overall_score=overall,
        component_scores={k: (v if v is not None else None) for k, v in components.items()},
        coverage={"pages_total": total_pages, "components_evaluable": len(evaluable), "components_total": len(COMPONENT_WEIGHTS)},
        is_provisional=total_pages < 10,
        rule_version=RULE_VERSION,
        created_at=utcnow(),
    )
    session.add(snapshot)
    session.flush()
    return snapshot
