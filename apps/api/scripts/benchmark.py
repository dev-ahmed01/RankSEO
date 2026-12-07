"""Scalability smoke test.

Seeds a demo site to a target scale, then measures the operations that have to
stay bounded as a site grows: ingestion, the analytics queries behind the
dashboard, the page inventory list, and a full opportunity-detection run.

Reports wall-clock time, peak RSS and the SQL statement count per phase, so a
regression in query behaviour (an N+1, an unbounded scan) shows up as a jump in
statements rather than only as a slower number.

Usage::

    python scripts/benchmark.py --pages 1000 --queries 500 --days 120
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import event, func, select  # noqa: E402


@dataclass
class Phase:
    name: str
    seconds: float
    statements: int
    peak_rss_mb: float
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "phase": self.name,
            "seconds": round(self.seconds, 3),
            "sql_statements": self.statements,
            "peak_rss_mb": round(self.peak_rss_mb, 1),
            **({"detail": self.detail} if self.detail else {}),
        }


def _rss_mb() -> float:
    """Resident set size without requiring psutil."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        # K32GetProcessMemoryInfo lives in kernel32 on modern Windows; psapi.dll
        # forwards it but is not always importable from ctypes.windll.
        get_info = getattr(ctypes.windll.kernel32, "K32GetProcessMemoryInfo", None)
        if get_info is None:  # pragma: no cover - older Windows
            get_info = ctypes.windll.psapi.GetProcessMemoryInfo
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        if not get_info(
            ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):  # pragma: no cover - API failure
            return 0.0
        return counters.PeakWorkingSetSize / (1024 * 1024)
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


class StatementCounter:
    """Counts SQL statements so an N+1 shows up as a number, not a hunch."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.count = 0
        self._active = False

    def _on_execute(self, *_args, **_kwargs) -> None:
        if self._active:
            self.count += 1

    def install(self) -> None:
        event.listen(self.engine, "before_cursor_execute", self._on_execute)

    @contextmanager
    def measure(self):
        self.count = 0
        self._active = True
        try:
            yield self
        finally:
            self._active = False


PHASES: list[Phase] = []


@contextmanager
def phase(name: str, counter: StatementCounter):
    gc.collect()
    started = time.perf_counter()
    with counter.measure():
        detail: dict[str, Any] = {}
        yield detail
    elapsed = time.perf_counter() - started
    PHASES.append(Phase(name, elapsed, counter.count, _rss_mb(), detail))
    print(f"  {name:<44} {elapsed:7.2f}s  {counter.count:6d} stmts  {_rss_mb():7.1f} MB peak")


def main() -> int:
    parser = argparse.ArgumentParser(description="RankSEO scalability smoke test")
    parser.add_argument("--pages", type=int, default=1000)
    parser.add_argument("--queries", type=int, default=500)
    parser.add_argument("--days", type=int, default=120)
    parser.add_argument("--business", default="accommodation")
    parser.add_argument("--out", default="docs/benchmark-results.json")
    args = parser.parse_args()

    from rankseo.db import get_engine, session_scope
    from rankseo.fixtures.demo import business_by_key, seed_demo_workspace
    from rankseo.intelligence.opportunities import run_opportunity_detection
    from rankseo.models import Opportunity, Page, QueryCluster, SearchPageQueryDaily, Site

    counter = StatementCounter(get_engine())
    counter.install()

    business = business_by_key(args.business)
    print(f"\nSeeding {args.pages} pages and ~{args.queries} extra queries over {args.days} days\n")

    site_id: str | None = None
    workspace_id: str | None = None

    with session_scope() as session:
        with phase("seed: pages, snapshots and search rows", counter) as detail:
            _workspace, site = seed_demo_workspace(
                session,
                business,
                days=args.days,
                extra_pages=args.pages,
                extra_queries=args.queries,
            )
            session.commit()
            site_id = site.id
            workspace_id = site.workspace_id
            detail["pages"] = int(
                session.execute(select(func.count(Page.id)).where(Page.site_id == site.id)).scalar_one()
            )
            detail["page_query_rows"] = int(
                session.execute(
                    select(func.count(SearchPageQueryDaily.id)).where(
                        SearchPageQueryDaily.site_id == site.id
                    )
                ).scalar_one()
            )

    assert site_id and workspace_id

    # Each read is measured on its own connection/session, as a request would be.
    with session_scope() as session:
        site = session.get(Site, site_id)

        class FakeWorkspace:
            is_demo = True

        class FakeContext:
            def __init__(self, site_obj):
                self.site = site_obj
                self.id = site_obj.id
                self.workspace_id = site_obj.workspace_id
                self.workspace = FakeWorkspace()

        context = FakeContext(site)

        from rankseo.services.analytics import overview_payload

        with phase("read: overview dashboard payload", counter):
            overview_payload(session, context, window_days=28)

        with phase("read: overview again (warm cache)", counter):
            overview_payload(session, context, window_days=28)

    with session_scope() as session:
        from rankseo.api.crawls import PAGE_SORTS  # noqa: F401 - documents the sortable set

        with phase("read: page inventory, first 50 of N", counter) as detail:
            rows = list(
                session.execute(
                    select(Page)
                    .where(Page.site_id == site_id, Page.is_active.is_(True))
                    .order_by(Page.url.asc())
                    .limit(50)
                ).scalars()
            )
            detail["rows_returned"] = len(rows)

        with phase("read: page inventory, deep page (offset 900)", counter) as detail:
            rows = list(
                session.execute(
                    select(Page)
                    .where(Page.site_id == site_id, Page.is_active.is_(True))
                    .order_by(Page.url.asc())
                    .limit(50)
                    .offset(900)
                ).scalars()
            )
            detail["rows_returned"] = len(rows)

    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase("compute: full opportunity detection run", counter) as detail:
            outcome = run_opportunity_detection(session, site=site, trigger="benchmark")
            session.commit()
            detail["clusters"] = outcome.clusters
            detail["opportunities_created"] = outcome.created
            detail["clusters_excluded"] = outcome.excluded

    with session_scope() as session:
        site = session.get(Site, site_id)
        with phase("compute: idempotent re-run (no new data)", counter) as detail:
            outcome = run_opportunity_detection(session, site=site, trigger="benchmark-repeat")
            session.commit()
            detail["created"] = outcome.created
            detail["updated"] = outcome.updated

    with session_scope() as session:
        with phase("read: opportunities table, sorted by score", counter) as detail:
            rows = list(
                session.execute(
                    select(Opportunity)
                    .where(Opportunity.site_id == site_id)
                    .order_by(Opportunity.score.desc())
                    .limit(50)
                ).scalars()
            )
            detail["rows_returned"] = len(rows)

        with phase("read: cluster list, sorted by impressions", counter) as detail:
            rows = list(
                session.execute(
                    select(QueryCluster)
                    .where(QueryCluster.site_id == site_id)
                    .order_by(QueryCluster.impressions.desc())
                    .limit(50)
                ).scalars()
            )
            detail["rows_returned"] = len(rows)

    with session_scope() as session:
        totals = {
            "pages": int(
                session.execute(select(func.count(Page.id)).where(Page.site_id == site_id)).scalar_one()
            ),
            "page_query_rows": int(
                session.execute(
                    select(func.count(SearchPageQueryDaily.id)).where(
                        SearchPageQueryDaily.site_id == site_id
                    )
                ).scalar_one()
            ),
            "clusters": int(
                session.execute(
                    select(func.count(QueryCluster.id)).where(QueryCluster.site_id == site_id)
                ).scalar_one()
            ),
            "opportunities": int(
                session.execute(
                    select(func.count(Opportunity.id)).where(Opportunity.site_id == site_id)
                ).scalar_one()
            ),
        }

    import platform

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "hardware": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
        },
        "database": os.environ.get("RANKSEO_DATABASE_URL", "(default)").split("@")[-1],
        "scale": totals,
        "peak_rss_mb": round(_rss_mb(), 1),
        "phases": [p.as_dict() for p in PHASES],
    }

    print("\nTotals:", json.dumps(totals))
    print(f"Peak RSS for the whole run: {report['peak_rss_mb']} MB")

    repo_root = Path(__file__).resolve().parents[3]
    out_path = (repo_root / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
