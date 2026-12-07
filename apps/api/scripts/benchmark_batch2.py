"""Batch 2 scalability smoke test: Phase 4-6 at the scale the build contract
specifies — 5,000 metadata candidates, 1,000 published metadata versions,
100 experiments.

Builds on the exact same demo-seeding mechanism as ``benchmark.py``, then
drives the real Phase 4 bulk-generation pipeline, the real Phase 5
publish/manifest pipeline (not a shortcut — this also measures the
"rebuild and re-sign the whole manifest on every publish" design's actual
cost at scale), and the real Phase 6 evaluation engine across 100
experiments.

Usage::

    python scripts/benchmark_batch2.py --pages 1300 --queries 900 --days 120
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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
            "phase": self.name, "seconds": round(self.seconds, 3), "sql_statements": self.statements,
            "peak_rss_mb": round(self.peak_rss_mb, 1), **({"detail": self.detail} if self.detail else {}),
        }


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
    print(f"  {name:<52} {elapsed:7.2f}s  {counter.count:6d} stmts  {_rss_mb():7.1f} MB peak", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="RankSEO Batch 2 scalability smoke test")
    parser.add_argument("--pages", type=int, default=1850)
    parser.add_argument("--queries", type=int, default=1300)
    parser.add_argument("--days", type=int, default=120)
    parser.add_argument("--target-versions", type=int, default=1000)
    parser.add_argument("--target-experiments", type=int, default=100)
    parser.add_argument("--generation-pages", type=int, default=1850, help="pages to run direct metadata generation across")
    parser.add_argument("--out", default="docs/benchmark-batch2-results.json")
    args = parser.parse_args()

    from rankseo import tasks  # noqa: F401 - registers job handlers
    from rankseo.db import get_engine, session_scope
    from rankseo.experiments.engine import run_evaluation
    from rankseo.experiments.experiments import create_experiment
    from rankseo.fixtures.demo import business_by_key, seed_demo_workspace
    from rankseo.intelligence.opportunities import run_opportunity_detection
    from rankseo.models import (
        OPP_ACCEPTED,
        RECOMMENDATION_APPROVED,
        RECOMMENDATION_UNDER_REVIEW,
        ConnectorInstallation,
        MetadataCandidate,
        MetadataVersion,
        Opportunity,
        OptimisationRecommendation,
        Page,
        PublishingPolicy,
        SearchPageQueryDaily,
        Site,
    )
    from rankseo.optimisation.recommendations import apply_transition, generate_for_page
    from rankseo.publish.deployment import publish_recommendation
    from rankseo.publish.policy import default_policy_for
    from rankseo.publish.signing import issue_keypair

    counter = StatementCounter(get_engine())
    counter.install()

    business = business_by_key("accommodation")
    print(f"\nSeeding {args.pages} pages and ~{args.queries} extra queries over {args.days} days\n")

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
        with phase("compute: opportunity detection (prerequisite for generation)", counter) as detail:
            outcome = run_opportunity_detection(session, site=site, trigger="benchmark-batch2")
            session.commit()
            detail["opportunities_created"] = outcome.created

        with phase("accept every scored opportunity", counter) as detail:
            accepted = 0
            for opp in session.execute(select(Opportunity).where(Opportunity.site_id == site_id, Opportunity.score.isnot(None))).scalars():
                opp.status = OPP_ACCEPTED
                accepted += 1
            session.commit()
            detail["accepted"] = accepted

    # ---------------------------------------------------------- Phase 4 scale
    # Generate directly across every page rather than only pages with a
    # naturally-occurring Phase 3 opportunity: the fixture's search data
    # only makes a fraction of pages qualify as opportunities, which would
    # cap candidate volume well below the 5,000 target. Generating directly
    # per page (opportunity=None) is itself a real, supported Phase 4 path
    # (e.g. the "missing metadata" bulk-generation mode uses it too).
    with session_scope() as session:
        site = session.get(Site, site_id)
        page_ids = [p for p in session.execute(select(Page.id).where(Page.site_id == site_id).limit(args.generation_pages)).scalars()]
        with phase(f"Phase 4: generate metadata directly across {len(page_ids)} pages", counter) as detail:
            created = 0
            failed = 0
            for index, page_id in enumerate(page_ids):
                page = session.get(Page, page_id)
                try:
                    outcome = generate_for_page(session, page=page, site=site, opportunity=None)
                    if outcome.created:
                        created += 1
                except Exception:  # noqa: BLE001 - one page's failure must not abort the benchmark
                    session.rollback()
                    failed += 1
                if (index + 1) % 200 == 0:
                    session.commit()
            session.commit()
            detail["pages_targeted"] = len(page_ids)
            detail["recommendations_created"] = created
            detail["failed"] = failed
            detail["failure_rate"] = round(failed / len(page_ids), 4) if page_ids else 0.0

    with session_scope() as session:
        candidate_total = int(session.execute(select(func.count(MetadataCandidate.id)).where(MetadataCandidate.site_id == site_id)).scalar_one())
        recommendation_total = int(session.execute(select(func.count(OptimisationRecommendation.id)).where(OptimisationRecommendation.site_id == site_id)).scalar_one())
    print(f"  -> {candidate_total} metadata candidates, {recommendation_total} recommendations generated\n", flush=True)

    # ---------------------------------------------------------- Phase 5 scale
    with session_scope() as session:
        site = session.get(Site, site_id)
        keypair = issue_keypair()
        installation = ConnectorInstallation(
            workspace_id=workspace_id, site_id=site_id, signing_public_key=keypair.public_key_b64,
            signing_private_key_encrypted=keypair.private_key_encrypted, status="connected", publishing_enabled=True,
        )
        session.add(installation)
        # Benchmark-only configuration: raised rate limits so publishing
        # throughput itself can be measured, not the rate limiter. A real
        # operator would only raise this temporarily for a bulk migration.
        policy = default_policy_for(site_id, workspace_id)
        policy.mode = "approval_required"
        policy.min_quality_score = 0.0
        policy.min_evidence_confidence = "low"
        policy.max_changes_per_period = args.target_versions + 10
        policy.min_interval_days_between_changes = 0
        session.add(policy)
        session.commit()
        installation_id = installation.id

    publish_count = 0
    with session_scope() as session:
        site = session.get(Site, site_id)
        installation = session.get(ConnectorInstallation, installation_id)
        policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == site_id)).scalar_one()
        candidates_for_publish = list(
            session.execute(
                select(OptimisationRecommendation)
                .where(OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.status == RECOMMENDATION_UNDER_REVIEW)
                .limit(args.target_versions)
            ).scalars()
        )
        with phase(f"Phase 5: approve, schedule and publish up to {args.target_versions} recommendations", counter) as detail:
            # bypass_policy=True: this phase measures publish/manifest/sign
            # throughput at scale, not policy gating (already covered by
            # 33 dedicated functional tests in test_publishing_connector.py).
            # Many of these synthetic candidates were generated without a
            # backing opportunity and correctly end up at
            # confidence="insufficient_evidence" — a real, intentional
            # safety behaviour, not a bug — which would otherwise make most
            # of them legitimately fail the quality gate here.
            publish_failed = 0
            for recommendation in candidates_for_publish:
                try:
                    apply_transition(session, recommendation, RECOMMENDATION_APPROVED)
                    apply_transition(session, recommendation, "scheduled")
                    publish_recommendation(session, recommendation=recommendation, installation=installation, policy=policy, bypass_policy=True)
                    publish_count += 1
                    if publish_count % 200 == 0:
                        session.commit()
                except Exception as exc:  # noqa: BLE001 - one recommendation's failure must not abort the benchmark
                    session.rollback()
                    publish_failed += 1
                    print(f"    (publish failed for {recommendation.id}: {exc})")
            session.commit()
            detail["published"] = publish_count
            detail["failed"] = publish_failed
            denom = publish_count + publish_failed
            detail["failure_rate"] = round(publish_failed / denom, 4) if denom else 0.0
            detail["policy_bypassed"] = True

    with session_scope() as session:
        version_total = int(session.execute(select(func.count(MetadataVersion.id)).where(MetadataVersion.site_id == site_id)).scalar_one())
    print(f"  -> {version_total} metadata versions published\n", flush=True)

    with session_scope() as session:
        with phase("read: publishing version history, paginated (50 rows)", counter) as detail:
            rows = list(
                session.execute(
                    select(MetadataVersion).where(MetadataVersion.site_id == site_id)
                    .order_by(MetadataVersion.version_number.desc()).limit(50)
                ).scalars()
            )
            detail["rows_returned"] = len(rows)

        with phase("read: manifest build (full current-state snapshot)", counter) as detail:
            from rankseo.publish.manifests import build_manifest

            installation = session.get(ConnectorInstallation, installation_id)
            manifest = build_manifest(session, installation=installation)
            detail["entries"] = len(manifest.entries)

    # ---------------------------------------------------------- Phase 6 scale
    with session_scope() as session:
        site = session.get(Site, site_id)
        published_versions = list(
            session.execute(
                select(MetadataVersion).where(MetadataVersion.site_id == site_id, MetadataVersion.deployed_at.isnot(None))
                .limit(args.target_experiments)
            ).scalars()
        )
        with phase(f"Phase 6: create {args.target_experiments} experiments", counter) as detail:
            experiment_ids: list[str] = []
            for version in published_versions:
                page = session.get(Page, version.page_id)
                try:
                    experiment = create_experiment(session, site=site, page=page, metadata_version=version, experiment_type="title", observation_days=28)
                    experiment_ids.append(experiment.id)
                except Exception:  # noqa: BLE001
                    session.rollback()
            session.commit()
            detail["created"] = len(experiment_ids)

    with session_scope() as session:
        from rankseo.models import Experiment

        experiments = list(session.execute(select(Experiment).where(Experiment.site_id == site_id)).scalars())
        with phase(f"Phase 6: evaluate all {len(experiments)} experiments (window complete, sparse data)", counter) as detail:
            decisions: dict[str, int] = {}
            for experiment in experiments:
                evaluation = run_evaluation(session, experiment=experiment, today=(datetime.now(timezone.utc) + timedelta(days=400)).date())
                decisions[evaluation.decision] = decisions.get(evaluation.decision, 0) + 1
                session.commit()
            detail["decisions"] = decisions

    throughput = {}
    for p in PHASES:
        count = (p.detail or {}).get("recommendations_created") or (p.detail or {}).get("published") or (p.detail or {}).get("created")
        if count and p.seconds > 0:
            throughput[p.name] = round(count / p.seconds, 2)
    publish_phase = next((p for p in PHASES if p.name.startswith("Phase 5: approve")), None)
    publish_latency_ms = round((publish_phase.seconds * 1000 / max(publish_phase.detail.get("published", 1), 1)), 2) if publish_phase else None

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "hardware": {"platform": platform.platform(), "processor": platform.processor(), "python": sys.version.split()[0], "cpu_count": os.cpu_count()},
        "database": os.environ.get("RANKSEO_DATABASE_URL", "(default)").split("@")[-1],
        "scale": {"metadata_candidates": candidate_total, "recommendations": recommendation_total, "metadata_versions_published": version_total, "experiments": len(experiments)},
        "peak_rss_mb": round(_rss_mb(), 1),
        "records_per_second_by_phase": throughput,
        "avg_publish_latency_ms": publish_latency_ms,
        "phases": [p.as_dict() for p in PHASES],
    }
    print("\nScale achieved:", json.dumps(report["scale"]))
    print(f"Peak RSS for the whole run: {report['peak_rss_mb']} MB")

    repo_root = Path(__file__).resolve().parents[3]
    out_path = (repo_root / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
