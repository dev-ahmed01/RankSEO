"""Batch 3 (Phases 7-9) scalability smoke test.

Reuses the exact same seeding path Batch 2.1's benchmark used
(``fixtures.demo.seed_demo_workspace``) so this run sits on "at least
the existing Batch 2.1 benchmark dataset," per CLAUDE.md's Batch 3 scale
validation section, rather than a smaller or differently-shaped fixture.

Deliberately out of scope for this script: competitor monitoring's own
network-fetch latency. That cost is dominated by real HTTP round trips
to real competitor domains, bounded at <=20 URLs per competitor by
design (see docs/COMPETITOR_INTELLIGENCE.md) - it is not a database
scale question, so it is not benchmarked here; what *is* benchmarked is
competitive gap *detection* (the DB-bound comparison step) against
synthetically-seeded snapshots, which is the part that actually scales
with site size.

Run with unbuffered, persistently-logged output, e.g.:
    python -u scripts/benchmark_batch3.py > /tmp/benchmark3.log 2>&1
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import event, func, select  # noqa: E402


@dataclass
class Phase:
    name: str
    seconds: float = 0.0
    sql_statements: int = 0
    peak_rss_mb: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)


def _rss_mb() -> float:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        get_info = getattr(ctypes.windll.kernel32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        if not get_info(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return 0.0
        return counters.PeakWorkingSetSize / (1024 * 1024)
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


class StatementCounter:
    def __init__(self, engine):
        self.engine = engine
        self.count = 0

    def install(self):
        @event.listens_for(self.engine, "before_cursor_execute")
        def _before(conn, cursor, statement, parameters, context, executemany):
            self.count += 1


@contextlib.contextmanager
def phase(name: str, counter: StatementCounter):
    gc.collect()
    start_count = counter.count
    started = time.perf_counter()
    record = Phase(name=name)
    try:
        yield record.detail
    finally:
        record.seconds = round(time.perf_counter() - started, 3)
        record.sql_statements = counter.count - start_count
        record.peak_rss_mb = round(_rss_mb(), 1)
        PHASES.append(record)
        print(
            f"  {name:<70} {record.seconds:>8.2f}s {record.sql_statements:>8} stmts {record.peak_rss_mb:>8.1f} MB peak",
            flush=True,
        )


PHASES: list[Phase] = []


def main() -> int:
    parser = argparse.ArgumentParser(description="RankSEO Batch 3 (Phases 7-9) scalability smoke test")
    parser.add_argument("--pages", type=int, default=1850)
    parser.add_argument("--queries", type=int, default=1300)
    parser.add_argument("--days", type=int, default=120)
    parser.add_argument("--competitor-snapshots", type=int, default=50)
    parser.add_argument("--out", default="docs/benchmark-batch3-results.json")
    args = parser.parse_args()

    from rankseo import tasks  # noqa: F401 - registers job handlers
    from rankseo.aeo.readiness import compute_geo_aeo_readiness
    from rankseo.competitive.opportunities import detect_competitive_gaps
    from rankseo.db import get_engine, session_scope
    from rankseo.fixtures.demo import business_by_key, seed_demo_workspace
    from rankseo.geo.entities import sync_geographic_entities
    from rankseo.geo.local_seo import compute_local_seo_assessment
    from rankseo.intelligence.opportunities import run_opportunity_detection
    from rankseo.models import (
        BusinessLocation,
        CompetitorDomain,
        CompetitorPageSnapshot,
        ContentGapBrief,
        GeographicEntity,
        InternalLinkRecommendation,
        Opportunity,
        Page,
        SearchPageQueryDaily,
        Site,
        TechnicalIssue,
        Workspace,
    )
    from rankseo.technical.engine import run_technical_audit

    counter = StatementCounter(get_engine())
    counter.install()

    business = business_by_key("accommodation")
    print(f"\nSeeding {args.pages} pages and ~{args.queries} extra queries over {args.days} days (Batch 2.1 scale, reused)\n", flush=True)

    with session_scope() as session:
        with phase("seed: pages, snapshots and search rows", counter) as detail:
            _workspace, site = seed_demo_workspace(session, business, days=args.days, extra_pages=args.pages, extra_queries=args.queries)
            session.commit()
            site_id, workspace_id = site.id, site.workspace_id
            detail["pages"] = int(session.execute(select(func.count(Page.id)).where(Page.site_id == site.id)).scalar_one())
            detail["page_query_rows"] = int(
                session.execute(select(func.count(SearchPageQueryDaily.id)).where(SearchPageQueryDaily.site_id == site.id)).scalar_one()
            )

    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase("prerequisite: opportunity detection (query clusters for geo/content to use)", counter) as detail:
            outcome = run_opportunity_detection(session, site=site, trigger="benchmark-batch3")
            session.commit()
            detail["clusters_built"] = outcome.clusters

    # -------------------------------------------------------------- Phase 7
    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase(f"Phase 7: technical audit across {args.pages} pages", counter) as detail:
            audit_outcome = run_technical_audit(session, site=site, trigger="benchmark-batch3")
            session.commit()
            detail["pages_evaluated"] = audit_outcome.run.pages_evaluated
            detail["issues_detected"] = audit_outcome.issues_detected
            detail["issues_new"] = audit_outcome.issues_new

    with session_scope() as session:
        issue_total = int(session.execute(select(func.count(TechnicalIssue.id)).where(TechnicalIssue.site_id == site_id)).scalar_one())
    print(f"  -> {issue_total} technical issues persisted\n", flush=True)

    # Rerun once more to measure the dedup/reconciliation path at scale,
    # not just first-run creation (the realistic steady-state cost).
    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase("Phase 7: second audit run (dedup/reconciliation path)", counter) as detail:
            second = run_technical_audit(session, site=site, trigger="benchmark-batch3")
            session.commit()
            detail["issues_new"] = second.issues_new
            detail["issues_auto_resolved"] = second.issues_auto_resolved

    # -------------------------------------------------------------- Phase 8
    # Timed as three separate phases, not one combined call, specifically
    # so the internal-linking step's own cost is visible on its own line -
    # it is the one with the O(n^2)-shaped risk at this scale.
    from rankseo.content.decay import run_content_decay_detection
    from rankseo.content.gaps import detect_content_gaps
    from rankseo.content.linking import detect_internal_link_opportunities
    from rankseo.db import utcnow as _utcnow

    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase(f"Phase 8a: content gap detection across {args.pages} pages", counter) as detail:
            gaps_outcome = detect_content_gaps(session, site=site, trigger="benchmark-batch3")
            session.commit()
            detail["gaps_created"] = gaps_outcome.created
            detail["gaps_skipped_insufficient_evidence"] = gaps_outcome.skipped_insufficient_evidence

    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase(f"Phase 8b: content decay classification across {args.pages} pages", counter) as detail:
            decay_outcome = run_content_decay_detection(session, site=site, final_through=_utcnow().date(), trigger="benchmark-batch3")
            session.commit()
            detail["decay_created"] = decay_outcome.created
            detail["decay_insufficient_evidence"] = decay_outcome.insufficient_evidence

    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase(f"Phase 8c: internal linking (token-index candidate retrieval) across {args.pages} pages", counter) as detail:
            linking_outcome = detect_internal_link_opportunities(session, site=site, trigger="benchmark-batch3")
            session.commit()
            detail["linking_created"] = linking_outcome.created
            detail["linking_graph_stats"] = {
                "page_count": linking_outcome.graph_stats.page_count,
                "orphan_candidates": linking_outcome.graph_stats.orphan_candidates,
                "avg_inbound_links": linking_outcome.graph_stats.avg_inbound_links,
                "max_depth": linking_outcome.graph_stats.max_depth,
            }

    with session_scope() as session:
        gap_total = int(session.execute(select(func.count(ContentGapBrief.id)).where(ContentGapBrief.site_id == site_id)).scalar_one())
        link_total = int(session.execute(select(func.count(InternalLinkRecommendation.id)).where(InternalLinkRecommendation.site_id == site_id)).scalar_one())
    print(f"  -> {gap_total} content gap briefs, {link_total} internal link recommendations\n", flush=True)

    # -------------------------------------------------------------- Phase 9
    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase("Phase 9: geographic entity sync + local SEO + GEO/AEO readiness", counter) as detail:
            geo_outcome = sync_geographic_entities(session, site=site)
            local_seo = compute_local_seo_assessment(session, site=site)
            readiness = compute_geo_aeo_readiness(session, site=site)
            session.commit()
            detail["geo_entities"] = geo_outcome.entities
            detail["local_seo_overall_score"] = local_seo.overall_score
            detail["geo_aeo_overall_score"] = readiness.overall_score

    with session_scope() as session:
        site = session.get(Site, site_id)
        workspace = session.get(Workspace, workspace_id)
        with phase(f"Phase 9: competitive gap detection against {args.competitor_snapshots} seeded competitor snapshots", counter) as detail:
            competitor = CompetitorDomain(workspace_id=workspace.id, site_id=site.id, name="Benchmark Rival", domain="benchmark-rival.test")
            session.add(competitor)
            session.flush()
            for i in range(args.competitor_snapshots):
                session.add(
                    CompetitorPageSnapshot(
                        workspace_id=workspace.id, site_id=site.id, competitor_id=competitor.id,
                        url=f"https://benchmark-rival.test/page-{i}", status_code=200,
                        title=f"Benchmark Rival Service Page {i} With Extra Topic Coverage Terms",
                        headings={"h1": [f"Rival Topic {i} Specialist Coverage"]},
                        word_count=400,
                    )
                )
            session.flush()
            session.commit()
            comp_outcome = detect_competitive_gaps(session, site=site, competitor=competitor)
            session.commit()
            detail["competitive_opportunities_created"] = comp_outcome.created
            detail["competitive_opportunities_skipped_excluded"] = comp_outcome.skipped_excluded

    with session_scope() as session:
        location_count = int(session.execute(select(func.count(BusinessLocation.id)).where(BusinessLocation.site_id == site_id)).scalar_one())
        geo_entity_count = int(session.execute(select(func.count(GeographicEntity.id)).where(GeographicEntity.site_id == site_id)).scalar_one())
        competitive_opp_count = int(
            session.execute(select(func.count(Opportunity.id)).where(Opportunity.site_id == site_id, Opportunity.type == "competitive_gap")).scalar_one()
        )
    print(f"  -> {geo_entity_count} geographic entities, {competitive_opp_count} competitive opportunities, {location_count} business locations\n", flush=True)

    peak_rss = max((p.peak_rss_mb for p in PHASES), default=0.0)
    report = {
        "hardware": {"cpu_count": __import__("os").cpu_count()},
        "database": str(get_engine().url),
        "scale": {
            "pages": args.pages,
            "technical_issues": issue_total,
            "content_gap_briefs": gap_total,
            "internal_link_recommendations": link_total,
            "geographic_entities": geo_entity_count,
            "competitive_opportunities": competitive_opp_count,
        },
        "peak_rss_mb": peak_rss,
        "phases": [p.__dict__ for p in PHASES],
    }
    repo_root = Path(__file__).resolve().parents[3]
    out_path = (repo_root / args.out).resolve()
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    print(f"Scale achieved: {json.dumps(report['scale'])}", flush=True)
    print(f"Peak RSS for the whole run: {peak_rss} MB", flush=True)
    print(f"Wrote {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
