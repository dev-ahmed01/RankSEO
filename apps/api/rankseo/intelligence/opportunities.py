"""Opportunity detection: clusters -> matched pages -> explained, scored items.

Every opportunity carries reason codes, evidence rows and the window it was
computed over. Technical issues with no search data are stored as ``diagnosis``
items without a data-driven score, so a missing meta description never competes
numerically with a measured CTR gap.

The run is idempotent: items are deduped on
``(site, type, page, cluster)`` and recomputation updates the existing row,
preserving status, notes and history.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..metrics import (
    GRAIN_PAGE_QUERY_DAILY,
    ComparisonWindows,
    MetricTotals,
    build_comparison_windows,
    pct_change,
    safe_ctr,
    weighted_position,
)
from ..models import (
    DATA_SOURCE_FIXTURE,
    OPP_DISMISSED,
    OPP_NEW,
    ClusterMember,
    ExcludedQueryLog,
    Opportunity,
    OpportunityEvidence,
    OpportunityRun,
    Page,
    QueryCluster,
    SearchPageQueryDaily,
    Site,
)
from ..security import stable_hash
from .baselines import BaselineTable, incremental_clicks_estimate
from .cluster import QueryStat, build_clusters
from .intent import classify_intent, is_branded
from .relevance import (
    BusinessFacts,
    check_exclusions,
    page_eligible_for_targeting,
    score_relevance,
)
from .scoring import ScoreWeights, build_default_components, compute_score

log = logging.getLogger(__name__)

TYPE_LOW_CTR = "high_impressions_low_ctr"
TYPE_NEAR_PAGE_ONE = "near_page_one"
TYPE_RISING_DEMAND = "rising_demand"
TYPE_DECLINING = "declining_performance"
TYPE_MISSING_METADATA = "missing_metadata"
TYPE_DUPLICATE_METADATA = "duplicate_metadata"
TYPE_CANNIBALISATION = "potential_cannibalisation"

ACTION_METADATA = "metadata"
ACTION_CONTENT = "content"
ACTION_TECHNICAL = "technical_review"

# Thresholds (all overridable per site via business_profile.scoring_settings).
DEFAULTS: dict[str, Any] = {
    "window_days": 28,
    "similarity_threshold": 0.6,
    "min_impressions_for_scoring": 30,
    "min_impressions_low_ctr": 100,
    "near_page_one_min": 8.0,
    "near_page_one_max": 20.0,
    "rising_demand_min_relative_change": 0.25,
    "declining_min_relative_change": -0.25,
    "min_impressions_for_trend": 50,
    "min_score_to_report": 20,
    "max_opportunities_per_run": 2000,
    "cannibalisation_min_pages": 2,
    "cannibalisation_min_impressions": 50,
}


def thresholds_for(site: Site) -> dict[str, Any]:
    merged = dict(DEFAULTS)
    profile = getattr(site, "business_profile", None)
    settings_blob = getattr(profile, "scoring_settings", None) or {}
    overrides = settings_blob.get("thresholds") if isinstance(settings_blob, dict) else None
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            if key in merged and isinstance(value, (int, float)):
                merged[key] = value
    return merged


@dataclass(slots=True)
class ClusterWindowStats:
    cluster_key: str
    label: str
    clicks: int = 0
    impressions: int = 0
    sum_top_position: float = 0.0
    by_page: dict[str, MetricTotals] = field(default_factory=dict)
    devices: dict[str, int] = field(default_factory=dict)

    @property
    def ctr(self) -> float | None:
        return safe_ctr(self.clicks, self.impressions)

    @property
    def avg_position(self) -> float | None:
        return weighted_position(self.sum_top_position, self.impressions)

    def dominant_device(self) -> str:
        if not self.devices:
            return "all"
        return max(sorted(self.devices.items()), key=lambda item: item[1])[0]


@dataclass(slots=True)
class RunOutcome:
    run: OpportunityRun
    created: int = 0
    updated: int = 0
    closed: int = 0
    excluded: int = 0
    clusters: int = 0
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ loading
def _load_query_rows(
    session: Session, site: Site, *, start: date, end: date, source: str | None
) -> list[SearchPageQueryDaily]:
    stmt = select(SearchPageQueryDaily).where(
        SearchPageQueryDaily.site_id == site.id,
        SearchPageQueryDaily.workspace_id == site.workspace_id,
        SearchPageQueryDaily.date >= start,
        SearchPageQueryDaily.date <= end,
    )
    if source:
        stmt = stmt.where(SearchPageQueryDaily.source == source)
    return list(session.execute(stmt).scalars())


def _dominant_source(session: Session, site: Site) -> str:
    row = session.execute(
        select(SearchPageQueryDaily.source, func.sum(SearchPageQueryDaily.impressions))
        .where(
            SearchPageQueryDaily.site_id == site.id,
            SearchPageQueryDaily.workspace_id == site.workspace_id,
        )
        .group_by(SearchPageQueryDaily.source)
        .order_by(func.sum(SearchPageQueryDaily.impressions).desc())
        .limit(1)
    ).first()
    return row[0] if row else DATA_SOURCE_FIXTURE


def _page_lookup(session: Session, site: Site) -> tuple[dict[str, Page], dict[str, Page]]:
    pages = list(
        session.execute(
            select(Page).where(Page.site_id == site.id, Page.workspace_id == site.workspace_id)
        ).scalars()
    )
    by_url = {page.url: page for page in pages}
    by_id = {page.id: page for page in pages}
    return by_url, by_id


# ---------------------------------------------------------------- main entry
def run_opportunity_detection(
    session: Session,
    *,
    site: Site,
    trigger: str = "manual",
    job_run_id: str | None = None,
    window_days: int | None = None,
    final_through: date | None = None,
    cancel_check: Callable[[], bool] | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> RunOutcome:
    from ..gsc.client import final_data_through

    config = thresholds_for(site)
    weights = ScoreWeights.from_settings(
        (getattr(site.business_profile, "scoring_settings", None) or {}) if site.business_profile else None
    )
    days = int(window_days or config["window_days"])
    final = final_through or _latest_final_date(session, site) or final_data_through()
    windows = build_comparison_windows(final_through=final, days=days)
    source = _dominant_source(session, site)
    facts = BusinessFacts.from_profile(site.business_profile)

    run = OpportunityRun(
        workspace_id=site.workspace_id,
        site_id=site.id,
        job_run_id=job_run_id,
        trigger=trigger,
        rule_version=weights.version,
        weights=weights.as_mapping(),
        current_window_start=windows.current_start,
        current_window_end=windows.current_end,
        prior_window_start=windows.prior_start,
        prior_window_end=windows.prior_end,
        window_days=days,
        data_source=source,
    )
    session.add(run)
    session.flush()
    outcome = RunOutcome(run=run)

    def report(fraction: float, message: str) -> None:
        if progress:
            progress(fraction, message)

    report(0.05, "Loading search data")
    current_rows = _load_query_rows(
        session, site, start=windows.current_start, end=windows.current_end, source=source
    )
    prior_rows = _load_query_rows(
        session, site, start=windows.prior_start, end=windows.prior_end, source=source
    )
    pages_by_url, pages_by_id = _page_lookup(session, site)

    if not current_rows:
        run.status = "succeeded"
        run.finished_at = utcnow()
        run.coverage = {
            "query_rows_current": 0,
            "note": "No page+query search data in the current window; only technical diagnoses were produced.",
            **windows.as_dict(),
        }
        outcome.notes.append("no_search_data")
        technical = _detect_technical(session, site, run, pages_by_url)
        outcome.created += technical
        session.flush()
        return outcome

    report(0.15, "Building CTR baselines")
    baselines = _build_baselines(current_rows, facts, windows)
    run.ctr_baselines = baselines.as_dict()

    report(0.25, "Clustering queries")
    current_stats, current_by_query = _aggregate_queries(current_rows)
    prior_stats = _aggregate_queries(prior_rows)[1]
    manual_overrides = _manual_overrides(site)
    clusters = build_clusters(
        current_stats,
        threshold=float(config["similarity_threshold"]),
        geo_vocabulary=[*facts.served_cities, *facts.excluded_locations, *facts.served_countries],
        service_vocabulary=[*facts.served_services, *facts.excluded_services],
        manual_overrides=manual_overrides,
    )
    outcome.clusters = len(clusters)
    run.clusters_built = len(clusters)

    report(0.4, f"Evaluating {len(clusters)} clusters")
    cluster_rows = _persist_clusters(
        session, site, run, clusters, current_rows, prior_stats, facts, windows, source
    )

    report(0.6, "Detecting opportunities")
    seen_keys: set[str] = set()
    max_items = int(config["max_opportunities_per_run"])

    for index, (cluster_row, stats, prior_totals) in enumerate(cluster_rows):
        if cancel_check and cancel_check():
            run.status = "cancelled"
            run.finished_at = utcnow()
            session.flush()
            return outcome
        if len(seen_keys) >= max_items:
            outcome.notes.append(f"opportunity cap of {max_items} reached")
            break
        if cluster_row.is_excluded:
            outcome.excluded += 1
            continue
        created, updated = _evaluate_cluster(
            session,
            site=site,
            run=run,
            cluster=cluster_row,
            stats=stats,
            prior_totals=prior_totals,
            baselines=baselines,
            facts=facts,
            windows=windows,
            weights=weights,
            config=config,
            pages_by_url=pages_by_url,
            pages_by_id=pages_by_id,
            source=source,
            seen_keys=seen_keys,
        )
        outcome.created += created
        outcome.updated += updated
        if index % 50 == 0:
            session.flush()
            report(0.6 + 0.25 * (index / max(len(cluster_rows), 1)), f"Evaluated {index} clusters")

    report(0.88, "Checking cannibalisation")
    cannibal_created, cannibal_updated = _detect_cannibalisation(
        session, site, run, cluster_rows, config, seen_keys, source
    )
    outcome.created += cannibal_created
    outcome.updated += cannibal_updated

    report(0.93, "Checking technical issues")
    outcome.created += _detect_technical(session, site, run, pages_by_url, seen_keys=seen_keys)

    report(0.97, "Closing resolved items")
    outcome.closed = _close_resolved(session, site, run, seen_keys)

    run.opportunities_created = outcome.created
    run.opportunities_updated = outcome.updated
    run.opportunities_closed = outcome.closed
    run.excluded_count = outcome.excluded
    run.status = "succeeded"
    run.finished_at = utcnow()
    run.coverage = {
        "query_rows_current": len(current_rows),
        "query_rows_prior": len(prior_rows),
        "distinct_queries_current": len(current_by_query),
        "clusters": len(clusters),
        "pages_known": len(pages_by_url),
        "source": source,
        "grain": GRAIN_PAGE_QUERY_DAILY,
        "coverage_caveat": (
            "Search Console omits anonymised queries, so query-level totals can be lower than "
            "page totals. Counts here describe stored rows, not complete Google coverage."
        ),
        **windows.as_dict(),
    }
    session.flush()
    report(1.0, "Opportunity run complete")
    return outcome


def _latest_final_date(session: Session, site: Site) -> date | None:
    row = session.execute(
        select(func.max(SearchPageQueryDaily.date)).where(
            SearchPageQueryDaily.site_id == site.id,
            SearchPageQueryDaily.workspace_id == site.workspace_id,
            SearchPageQueryDaily.is_final.is_(True),
        )
    ).scalar_one_or_none()
    return row


def _manual_overrides(site: Site) -> dict[str, str]:
    profile = getattr(site, "business_profile", None)
    blob = getattr(profile, "scoring_settings", None) or {}
    overrides = blob.get("cluster_overrides") if isinstance(blob, dict) else None
    if isinstance(overrides, dict):
        return {str(k): str(v) for k, v in overrides.items()}
    return {}


def _build_baselines(
    rows: Iterable[SearchPageQueryDaily], facts: BusinessFacts, windows: ComparisonWindows
) -> BaselineTable:
    table = BaselineTable(window=windows.as_dict())
    # Aggregate to (query, device) before bucketing so each observation carries a
    # meaningful average position rather than one noisy day.
    buckets: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    brand_cache: dict[str, bool | None] = {}
    for row in rows:
        key = (row.query_normalised, row.device or "all")
        agg = buckets[key]
        agg[0] += row.clicks
        agg[1] += row.impressions
        agg[2] += row.sum_top_position
    for (query, device), (clicks, impressions, sum_pos) in buckets.items():
        if impressions <= 0:
            continue
        if query not in brand_cache:
            brand_cache[query] = is_branded(query, facts.brand_terms)
        table.observe(
            position=weighted_position(sum_pos, impressions),
            device=device,
            branded=brand_cache[query],
            clicks=int(clicks),
            impressions=int(impressions),
        )
    return table


def _aggregate_queries(
    rows: Iterable[SearchPageQueryDaily],
) -> tuple[list[QueryStat], dict[str, QueryStat]]:
    by_query: dict[str, QueryStat] = {}
    for row in rows:
        stat = by_query.get(row.query_normalised)
        if stat is None:
            by_query[row.query_normalised] = QueryStat(
                query=row.query,
                clicks=row.clicks,
                impressions=row.impressions,
                sum_top_position=row.sum_top_position,
            )
        else:
            stat.clicks += row.clicks
            stat.impressions += row.impressions
            stat.sum_top_position += row.sum_top_position
    return list(by_query.values()), by_query


def _persist_clusters(
    session: Session,
    site: Site,
    run: OpportunityRun,
    clusters: list,
    current_rows: list[SearchPageQueryDaily],
    prior_stats: dict[str, QueryStat],
    facts: BusinessFacts,
    windows: ComparisonWindows,
    source: str,
) -> list[tuple[QueryCluster, ClusterWindowStats, MetricTotals]]:
    """Upsert clusters and members; return rows paired with their window stats."""
    rows_by_query: dict[str, list[SearchPageQueryDaily]] = defaultdict(list)
    for row in current_rows:
        rows_by_query[row.query_normalised].append(row)

    # Existing clusters keyed both by cluster_key and by any member query hash,
    # so a shifting seed reuses the same cluster instead of churning.
    existing_by_key = {
        row.cluster_key: row
        for row in session.execute(
            select(QueryCluster).where(
                QueryCluster.site_id == site.id, QueryCluster.workspace_id == site.workspace_id
            )
        ).scalars()
    }
    member_to_cluster = {
        query_hash: cluster_id
        for query_hash, cluster_id in session.execute(
            select(ClusterMember.query_hash, ClusterMember.cluster_id).where(
                ClusterMember.site_id == site.id, ClusterMember.workspace_id == site.workspace_id
            )
        ).all()
    }
    clusters_by_id = {row.id: row for row in existing_by_key.values()}

    out: list[tuple[QueryCluster, ClusterWindowStats, MetricTotals]] = []
    for draft in clusters:
        row = existing_by_key.get(draft.cluster_key)
        if row is None:
            for member in draft.members:
                candidate_id = member_to_cluster.get(member.query_hash)
                if candidate_id and candidate_id in clusters_by_id:
                    row = clusters_by_id[candidate_id]
                    break
        if row is None:
            row = QueryCluster(
                workspace_id=site.workspace_id,
                site_id=site.id,
                cluster_key=draft.cluster_key,
                label=draft.label,
                locale=facts.locale,
            )
            session.add(row)
            session.flush()
            existing_by_key[draft.cluster_key] = row
            clusters_by_id[row.id] = row

        stats = ClusterWindowStats(cluster_key=draft.cluster_key, label=draft.label)
        exclusion_reasons: list[str] = []
        matched_terms: list[str] = []
        for member in draft.members:
            check = check_exclusions(member.query, facts)
            if check.is_excluded:
                exclusion_reasons.extend(check.reasons)
                matched_terms.extend(check.matched_terms)
                session.merge(
                    ExcludedQueryLog(
                        id=stable_hash(f"{run.id}:{member.query_hash}")[:32],
                        workspace_id=site.workspace_id,
                        site_id=site.id,
                        run_id=run.id,
                        query=member.query,
                        query_hash=member.query_hash,
                        cluster_label=draft.label,
                        impressions=member.impressions,
                        clicks=member.clicks,
                        reasons=check.reasons,
                        matched_terms=check.matched_terms,
                    )
                )
            for day_row in rows_by_query.get(member.normalised, ()):
                stats.clicks += day_row.clicks
                stats.impressions += day_row.impressions
                stats.sum_top_position += day_row.sum_top_position
                totals = stats.by_page.setdefault(
                    day_row.page_url, MetricTotals(grain=GRAIN_PAGE_QUERY_DAILY)
                )
                totals.add(
                    clicks=day_row.clicks,
                    impressions=day_row.impressions,
                    sum_top_position=day_row.sum_top_position,
                    on=day_row.date,
                )
                device = day_row.device or "all"
                stats.devices[device] = stats.devices.get(device, 0) + day_row.impressions

        intent_result = classify_intent(
            draft.label,
            brand_terms=facts.brand_terms,
            geo_terms=facts.served_cities,
            service_terms=facts.served_services,
        )
        row.label = draft.label
        row.head_terms = draft.head_terms
        row.geo_terms = draft.geo_terms
        row.service_terms = draft.service_terms
        row.intent = intent_result.intent
        row.intent_confidence = intent_result.confidence
        row.is_branded = is_branded(draft.label, facts.brand_terms)
        row.query_count = draft.query_count
        row.clicks = stats.clicks
        row.impressions = stats.impressions
        row.ctr = stats.ctr
        row.avg_position = stats.avg_position
        row.window_start = windows.current_start
        row.window_end = windows.current_end
        row.is_excluded = bool(exclusion_reasons)
        row.exclusion_reasons = sorted(set(exclusion_reasons))
        row.rule_version = run.rule_version
        row.data_source = source
        if matched_terms:
            row.manual_override = {
                **(row.manual_override or {}),
                "excluded_matched_terms": sorted(set(matched_terms)),
            }

        _sync_members(session, site, row, draft)

        prior = MetricTotals(grain=GRAIN_PAGE_QUERY_DAILY)
        for member in draft.members:
            prior_stat = prior_stats.get(member.normalised)
            if prior_stat:
                prior.add(
                    clicks=prior_stat.clicks,
                    impressions=prior_stat.impressions,
                    sum_top_position=prior_stat.sum_top_position,
                )
        out.append((row, stats, prior))
    session.flush()
    return out


def _sync_members(session: Session, site: Site, cluster: QueryCluster, draft) -> None:
    existing = {
        member.query_hash: member
        for member in session.execute(
            select(ClusterMember).where(
                ClusterMember.cluster_id == cluster.id, ClusterMember.workspace_id == site.workspace_id
            )
        ).scalars()
    }
    for member in draft.members:
        row = existing.pop(member.query_hash, None)
        if row is None:
            row = ClusterMember(
                workspace_id=site.workspace_id,
                site_id=site.id,
                cluster_id=cluster.id,
                query=member.query,
                query_normalised=member.normalised,
                query_hash=member.query_hash,
            )
            session.add(row)
        row.similarity = member.similarity
        row.clicks = member.clicks
        row.impressions = member.impressions
        row.sum_top_position = member.sum_top_position
        if row.assignment != "manual":
            row.assignment = member.assignment
    for stale in existing.values():
        if stale.assignment != "manual":
            session.delete(stale)


# ------------------------------------------------------------- per-cluster
def _evaluate_cluster(
    session: Session,
    *,
    site: Site,
    run: OpportunityRun,
    cluster: QueryCluster,
    stats: ClusterWindowStats,
    prior_totals: MetricTotals,
    baselines: BaselineTable,
    facts: BusinessFacts,
    windows: ComparisonWindows,
    weights: ScoreWeights,
    config: dict[str, Any],
    pages_by_url: dict[str, Page],
    pages_by_id: dict[str, Page],
    source: str,
    seen_keys: set[str],
) -> tuple[int, int]:
    created = updated = 0
    if stats.impressions < int(config["min_impressions_for_scoring"]):
        return 0, 0

    page_url, page_totals = _best_page(stats)
    if page_url is None or page_totals is None:
        return 0, 0
    page = pages_by_url.get(page_url)
    page_eligible, eligibility_reasons = (True, [])
    if page is not None:
        page_eligible, eligibility_reasons = page_eligible_for_targeting(page)

    relevance = score_relevance(
        cluster.label,
        facts,
        page_text=(page.visible_text_excerpt if page else "") or "",
        page_title=page.title if page else None,
        page_h1=page.h1 if page else None,
        page_observed_impressions=page_totals.impressions,
        page_is_eligible=page_eligible,
    )

    baseline = baselines.lookup(
        position=page_totals.avg_position,
        device=stats.dominant_device(),
        branded=cluster.is_branded,
    )
    relative_change = pct_change(stats.impressions, prior_totals.impressions)
    reference = _reference_impressions(session, site, run)

    components = build_default_components(
        impressions=stats.impressions,
        reference_impressions=reference,
        relevance=relevance.score,
        relevance_evidence=relevance.evidence,
        intent=cluster.intent,
        intent_confidence=cluster.intent_confidence,
        actual_ctr=page_totals.ctr,
        baseline_ctr=baseline.ctr,
        baseline_sample=baseline.sample,
        avg_position=page_totals.avg_position,
        relative_change=relative_change,
        weights=weights,
    )
    result = compute_score(
        components,
        weights=weights,
        exclusion_reasons=cluster.exclusion_reasons if cluster.is_excluded else None,
        requires_review=relevance.requires_review or not page_eligible,
    )
    if result.is_excluded:
        return 0, 0
    if result.score is not None and result.score < float(config["min_score_to_report"]):
        return 0, 0

    detected: list[tuple[str, str, str, list[str]]] = []

    gap_available = baseline.available and page_totals.ctr is not None
    if (
        gap_available
        and page_totals.impressions >= int(config["min_impressions_low_ctr"])
        and page_totals.ctr < (baseline.ctr or 0)
    ):
        detected.append(
            (
                TYPE_LOW_CTR,
                ACTION_METADATA,
                (
                    f"{page_totals.impressions:,} impressions at {page_totals.ctr:.2%} CTR against a "
                    f"site cohort baseline of {baseline.ctr:.2%} "
                    f"(cohort {baseline.level}, {baseline.sample:,} impressions)."
                ),
                ["ctr_below_site_cohort_baseline", f"cohort_{baseline.level}"],
            )
        )

    position = page_totals.avg_position
    if position is not None and float(config["near_page_one_min"]) <= position <= float(
        config["near_page_one_max"]
    ):
        detected.append(
            (
                TYPE_NEAR_PAGE_ONE,
                ACTION_METADATA,
                (
                    f"Average position {position:.1f} over {windows.days} complete days. "
                    "Positions 8-20 are treated as 'near page one' by a RankSEO heuristic, "
                    "not by any Google rule."
                ),
                ["near_page_one_heuristic"],
            )
        )

    trend_sample_ok = (
        prior_totals.impressions >= int(config["min_impressions_for_trend"])
        and stats.impressions >= int(config["min_impressions_for_trend"])
    )
    if relative_change is not None and trend_sample_ok:
        if relative_change >= float(config["rising_demand_min_relative_change"]):
            detected.append(
                (
                    TYPE_RISING_DEMAND,
                    ACTION_CONTENT,
                    (
                        f"Impressions rose {relative_change:+.0%} from {prior_totals.impressions:,} to "
                        f"{stats.impressions:,} between two complete {windows.days}-day windows. "
                        "This is a demand proxy from observed site impressions, not market search volume."
                    ),
                    ["rising_impressions_proxy"],
                )
            )
        clicks_change = pct_change(stats.clicks, prior_totals.clicks)
        if (
            relative_change <= float(config["declining_min_relative_change"])
            or (clicks_change is not None and clicks_change <= float(config["declining_min_relative_change"]))
        ):
            detected.append(
                (
                    TYPE_DECLINING,
                    ACTION_TECHNICAL,
                    (
                        f"Clicks moved {('%+.0f%%' % (clicks_change * 100)) if clicks_change is not None else 'n/a'} "
                        f"and impressions {relative_change:+.0%} between two complete {windows.days}-day windows. "
                        "A decline is a signal to investigate, not a confirmed diagnosis."
                    ),
                    ["declining_performance"],
                )
            )

    for opportunity_type, action, explanation, reason_codes in detected:
        dedupe_key = _dedupe_key(opportunity_type, page.id if page else None, cluster.id)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        was_created = _upsert_opportunity(
            session,
            site=site,
            run=run,
            dedupe_key=dedupe_key,
            opportunity_type=opportunity_type,
            kind="opportunity",
            page=page,
            page_url=page_url,
            cluster=cluster,
            title=_title_for(opportunity_type, cluster.label, page_url),
            action=action,
            explanation=explanation + " " + relevance.explanation,
            reason_codes=sorted(set(reason_codes + result.reason_codes + relevance.reasons)),
            result=result,
            stats=page_totals,
            baseline=baseline,
            relative_change=relative_change,
            windows=windows,
            source=source,
            requires_review=relevance.requires_review or not page_eligible,
            eligibility_reasons=eligibility_reasons,
            relevance_explanation=relevance.explanation,
        )
        if was_created:
            created += 1
        else:
            updated += 1
    return created, updated


def _best_page(stats: ClusterWindowStats) -> tuple[str | None, MetricTotals | None]:
    """The page Google already shows most often for this cluster."""
    if not stats.by_page:
        return None, None
    url, totals = max(
        sorted(stats.by_page.items()), key=lambda item: (item[1].impressions, item[1].clicks)
    )
    return url, totals


def _reference_impressions(session: Session, site: Site, run: OpportunityRun) -> float:
    """Site high-water cluster impressions, so demand is scored site-relative."""
    value = session.execute(
        select(func.max(QueryCluster.impressions)).where(
            QueryCluster.site_id == site.id, QueryCluster.workspace_id == site.workspace_id
        )
    ).scalar_one_or_none()
    return float(value or 0.0)


def _title_for(opportunity_type: str, cluster_label: str, page_url: str) -> str:
    from urllib.parse import urlsplit

    path = urlsplit(page_url).path or "/"
    labels = {
        TYPE_LOW_CTR: "Low CTR for",
        TYPE_NEAR_PAGE_ONE: "Near page one for",
        TYPE_RISING_DEMAND: "Rising demand for",
        TYPE_DECLINING: "Declining performance for",
    }
    return f"{labels.get(opportunity_type, opportunity_type)} “{cluster_label}” on {path}"[:300]


def _dedupe_key(opportunity_type: str, page_id: str | None, cluster_id: str | None) -> str:
    return f"{opportunity_type}:{page_id or 'nopage'}:{cluster_id or 'nocluster'}"


def _upsert_opportunity(
    session: Session,
    *,
    site: Site,
    run: OpportunityRun,
    dedupe_key: str,
    opportunity_type: str,
    kind: str,
    page: Page | None,
    page_url: str | None,
    cluster: QueryCluster | None,
    title: str,
    action: str,
    explanation: str,
    reason_codes: list[str],
    result,
    stats: MetricTotals | None,
    baseline,
    relative_change: float | None,
    windows: ComparisonWindows,
    source: str,
    requires_review: bool,
    eligibility_reasons: list[str],
    relevance_explanation: str = "",
) -> bool:
    existing = session.execute(
        select(Opportunity).where(
            Opportunity.site_id == site.id,
            Opportunity.workspace_id == site.workspace_id,
            Opportunity.dedupe_key == dedupe_key,
        )
    ).scalar_one_or_none()

    created = existing is None
    opportunity = existing or Opportunity(
        workspace_id=site.workspace_id,
        site_id=site.id,
        dedupe_key=dedupe_key,
        type=opportunity_type,
        status=OPP_NEW,
        first_seen_run_id=run.id,
    )
    if created:
        session.add(opportunity)

    # A dismissed item only re-opens on materially stronger evidence.
    if existing is not None and existing.status == OPP_DISMISSED:
        previous = existing.dismissed_score or existing.score or 0.0
        new_score = result.score or 0.0
        if new_score < previous + 10.0:
            existing.last_run_id = run.id
            existing.last_evaluated_at = utcnow()
            session.flush()
            return False
        existing.status = OPP_NEW
        existing.reopen_count += 1
        existing.status_note = (
            f"Re-opened automatically: score rose from {previous:.0f} to {new_score:.0f} "
            "(threshold: +10 points of material new evidence)."
        )

    opportunity.kind = kind
    opportunity.type = opportunity_type
    opportunity.page_id = page.id if page else None
    opportunity.page_url = page_url
    opportunity.cluster_id = cluster.id if cluster else None
    opportunity.cluster_label = cluster.label if cluster else None
    opportunity.title = title
    opportunity.recommended_action = action
    opportunity.recommendation_detail = _recommendation_detail(opportunity_type, action)
    opportunity.reason_codes = reason_codes[:40]
    opportunity.explanation = explanation.strip()
    opportunity.score = result.score
    opportunity.score_display = result.display
    opportunity.score_components = result.as_dict()
    opportunity.is_provisional = result.is_provisional
    opportunity.confidence = result.confidence
    opportunity.coverage = {
        "windows": windows.as_dict(),
        "baseline": baseline.as_dict() if baseline else None,
        "days_covered": stats.days_covered if stats else None,
        "grain": GRAIN_PAGE_QUERY_DAILY,
        "eligibility_reasons": eligibility_reasons,
    }
    if stats is not None:
        opportunity.clicks = stats.clicks
        opportunity.impressions = stats.impressions
        opportunity.ctr = stats.ctr
        opportunity.avg_position = stats.avg_position
    opportunity.baseline_ctr = baseline.ctr if baseline else None
    opportunity.baseline_sample = baseline.sample if baseline else None
    opportunity.incremental_clicks_estimate = incremental_clicks_estimate(
        impressions=stats.impressions if stats else None,
        baseline_ctr=baseline.ctr if baseline else None,
        actual_ctr=stats.ctr if stats else None,
    )
    opportunity.trend_change_pct = relative_change
    opportunity.requires_review = requires_review
    opportunity.is_excluded = False
    opportunity.rule_version = run.rule_version
    opportunity.window_start = windows.current_start
    opportunity.window_end = windows.current_end
    opportunity.data_source = source
    opportunity.last_run_id = run.id
    opportunity.last_evaluated_at = utcnow()
    session.flush()

    _record_evidence(
        session,
        opportunity,
        run,
        stats=stats,
        baseline=baseline,
        relative_change=relative_change,
        windows=windows,
        source=source,
        relevance_explanation=relevance_explanation,
        score=result,
    )
    return created


def _recommendation_detail(opportunity_type: str, action: str) -> str:
    details = {
        TYPE_LOW_CTR: (
            "Review the title and meta description so they match what this query is asking for. "
            "Google chooses the title link and snippet it displays, so a metadata change is an "
            "input to that decision, never a guaranteed search result."
        ),
        TYPE_NEAR_PAGE_ONE: (
            "Review on-page relevance and metadata for this query cluster. Meta descriptions are "
            "not a ranking factor; treat this as a relevance and click-through review."
        ),
        TYPE_RISING_DEMAND: (
            "Consider strengthening the page content for this growing cluster. Demand here is "
            "observed site impressions, not total market search volume."
        ),
        TYPE_DECLINING: (
            "Investigate before acting: check for ranking movement, seasonality, query-mix change "
            "and any concurrent site changes. A decline is not by itself a metadata problem."
        ),
        TYPE_MISSING_METADATA: "Add the missing title or meta description.",
        TYPE_DUPLICATE_METADATA: "Differentiate the duplicated metadata across these pages.",
        TYPE_CANNIBALISATION: (
            "Human review required: several URLs appear for the same query cluster. Confirm the "
            "intended canonical target before any change."
        ),
    }
    return details.get(opportunity_type, f"Recommended action: {action}.")


def _record_evidence(
    session: Session,
    opportunity: Opportunity,
    run: OpportunityRun,
    *,
    stats: MetricTotals | None,
    baseline,
    relative_change: float | None,
    windows: ComparisonWindows,
    source: str,
    relevance_explanation: str,
    score,
) -> None:
    session.query(OpportunityEvidence).filter(
        OpportunityEvidence.opportunity_id == opportunity.id,
        OpportunityEvidence.run_id == run.id,
    ).delete(synchronize_session=False)

    rows: list[tuple[str, str, dict[str, Any]]] = []
    if stats is not None:
        rows.append(
            (
                "observed_performance",
                "Observed performance in the current window",
                {
                    "clicks": stats.clicks,
                    "impressions": stats.impressions,
                    "ctr": stats.ctr,
                    "avg_position": stats.avg_position,
                    "days_covered": stats.days_covered,
                    "grain": GRAIN_PAGE_QUERY_DAILY,
                },
            )
        )
    if baseline is not None:
        rows.append(("ctr_baseline", "Site CTR baseline for this cohort", baseline.as_dict()))
    if relative_change is not None:
        rows.append(
            (
                "trend",
                "Window-over-window change",
                {"relative_change": relative_change, **windows.as_dict()},
            )
        )
    if relevance_explanation:
        rows.append(("business_relevance", "Business relevance assessment", {"explanation": relevance_explanation}))
    rows.append(("score_breakdown", f"Score breakdown ({score.weights_version})", score.as_dict()))

    for kind, label, value in rows:
        session.add(
            OpportunityEvidence(
                workspace_id=opportunity.workspace_id,
                opportunity_id=opportunity.id,
                run_id=run.id,
                kind=kind,
                label=label,
                value=value,
                source=source,
                observed_from=windows.current_start,
                observed_to=windows.current_end,
            )
        )


# -------------------------------------------------------- cannibalisation
def _detect_cannibalisation(
    session: Session,
    site: Site,
    run: OpportunityRun,
    cluster_rows: list[tuple[QueryCluster, ClusterWindowStats, MetricTotals]],
    config: dict[str, Any],
    seen_keys: set[str],
    source: str,
) -> tuple[int, int]:
    created = updated = 0
    min_pages = int(config["cannibalisation_min_pages"])
    min_impressions = int(config["cannibalisation_min_impressions"])
    for cluster, stats, _prior in cluster_rows:
        if cluster.is_excluded:
            continue
        competing = {
            url: totals
            for url, totals in stats.by_page.items()
            if totals.impressions >= min_impressions
        }
        if len(competing) < min_pages:
            continue
        dedupe_key = _dedupe_key(TYPE_CANNIBALISATION, None, cluster.id)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        ranked = sorted(competing.items(), key=lambda item: -item[1].impressions)
        detail = "; ".join(
            f"{url} ({totals.impressions:,} impressions, position "
            f"{totals.avg_position:.1f})" if totals.avg_position else f"{url} ({totals.impressions:,} impressions)"
            for url, totals in ranked[:5]
        )
        existing = session.execute(
            select(Opportunity).where(
                Opportunity.site_id == site.id,
                Opportunity.workspace_id == site.workspace_id,
                Opportunity.dedupe_key == dedupe_key,
            )
        ).scalar_one_or_none()
        is_new = existing is None
        opportunity = existing or Opportunity(
            workspace_id=site.workspace_id,
            site_id=site.id,
            dedupe_key=dedupe_key,
            type=TYPE_CANNIBALISATION,
            status=OPP_NEW,
            first_seen_run_id=run.id,
        )
        if is_new:
            session.add(opportunity)
        opportunity.kind = "diagnosis"
        opportunity.cluster_id = cluster.id
        opportunity.cluster_label = cluster.label
        opportunity.page_url = ranked[0][0]
        opportunity.title = f"{len(competing)} URLs competing for “{cluster.label}”"[:300]
        opportunity.recommended_action = ACTION_TECHNICAL
        opportunity.recommendation_detail = _recommendation_detail(TYPE_CANNIBALISATION, ACTION_TECHNICAL)
        opportunity.reason_codes = ["multiple_urls_same_cluster", "review_required"]
        opportunity.explanation = (
            f"Search Console shows {len(competing)} URLs receiving impressions for this query cluster: "
            f"{detail}. This is a candidate for review, not a confirmed diagnosis: Google may legitimately "
            "show different URLs for different queries inside one cluster."
        )
        opportunity.score = None
        opportunity.score_display = None
        opportunity.score_components = {"note": "Review item; no data-driven score is assigned."}
        opportunity.requires_review = True
        opportunity.is_provisional = True
        opportunity.confidence = "review_required"
        opportunity.clicks = stats.clicks
        opportunity.impressions = stats.impressions
        opportunity.ctr = stats.ctr
        opportunity.avg_position = stats.avg_position
        opportunity.rule_version = run.rule_version
        opportunity.window_start = run.current_window_start
        opportunity.window_end = run.current_window_end
        opportunity.data_source = source
        opportunity.last_run_id = run.id
        opportunity.last_evaluated_at = utcnow()
        session.flush()
        session.add(
            OpportunityEvidence(
                workspace_id=site.workspace_id,
                opportunity_id=opportunity.id,
                run_id=run.id,
                kind="competing_urls",
                label="URLs receiving impressions for this cluster",
                value={
                    "urls": [
                        {
                            "url": url,
                            "impressions": totals.impressions,
                            "clicks": totals.clicks,
                            "ctr": totals.ctr,
                            "avg_position": totals.avg_position,
                        }
                        for url, totals in ranked[:20]
                    ]
                },
                source=source,
                observed_from=run.current_window_start,
                observed_to=run.current_window_end,
            )
        )
        if is_new:
            created += 1
        else:
            updated += 1
    return created, updated


# ------------------------------------------------------------- technical
def _detect_technical(
    session: Session,
    site: Site,
    run: OpportunityRun,
    pages_by_url: dict[str, Page],
    *,
    seen_keys: set[str] | None = None,
) -> int:
    """Technical issues with no search data. Stored as diagnoses, never scored."""
    seen_keys = seen_keys if seen_keys is not None else set()
    created = 0
    by_title: dict[str, list[Page]] = defaultdict(list)
    by_description: dict[str, list[Page]] = defaultdict(list)

    for page in pages_by_url.values():
        if page.status_code != 200 or not page.crawl_eligible:
            continue
        missing: list[str] = []
        if not page.title:
            missing.append("title")
        if not page.meta_description:
            missing.append("meta description")
        if missing:
            key = _dedupe_key(TYPE_MISSING_METADATA, page.id, None)
            if key not in seen_keys:
                seen_keys.add(key)
                if _upsert_diagnosis(
                    session,
                    site=site,
                    run=run,
                    dedupe_key=key,
                    opportunity_type=TYPE_MISSING_METADATA,
                    page=page,
                    title=f"Missing {' and '.join(missing)} on {page.url_path}"[:300],
                    explanation=(
                        f"The crawl found no {' or '.join(missing)} on this page. "
                        "This is a technical finding from our crawl, with no search-performance score attached."
                    ),
                    reason_codes=[f"missing_{m.replace(' ', '_')}" for m in missing],
                ):
                    created += 1
        if page.title:
            by_title[page.title.strip().casefold()].append(page)
        if page.meta_description:
            by_description[page.meta_description.strip().casefold()].append(page)

    for bucket, field_name in ((by_title, "title"), (by_description, "meta description")):
        for value, pages in bucket.items():
            if len(pages) < 2:
                continue
            anchor = min(pages, key=lambda p: p.url)
            key = _dedupe_key(f"{TYPE_DUPLICATE_METADATA}_{field_name.replace(' ', '_')}", anchor.id, None)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            urls = sorted(p.url for p in pages)[:20]
            if _upsert_diagnosis(
                session,
                site=site,
                run=run,
                dedupe_key=key,
                opportunity_type=TYPE_DUPLICATE_METADATA,
                page=anchor,
                title=f"Duplicate {field_name} across {len(pages)} pages"[:300],
                explanation=(
                    f"{len(pages)} pages share the same {field_name}: “{value[:120]}”. "
                    f"Affected URLs include: {', '.join(urls[:5])}. "
                    "Technical finding from our crawl; no search-performance score attached."
                ),
                reason_codes=[f"duplicate_{field_name.replace(' ', '_')}"],
                evidence={"duplicate_urls": urls, "value": value[:300], "field": field_name},
            ):
                created += 1
    session.flush()
    return created


def _upsert_diagnosis(
    session: Session,
    *,
    site: Site,
    run: OpportunityRun,
    dedupe_key: str,
    opportunity_type: str,
    page: Page,
    title: str,
    explanation: str,
    reason_codes: list[str],
    evidence: dict[str, Any] | None = None,
) -> bool:
    existing = session.execute(
        select(Opportunity).where(
            Opportunity.site_id == site.id,
            Opportunity.workspace_id == site.workspace_id,
            Opportunity.dedupe_key == dedupe_key,
        )
    ).scalar_one_or_none()
    is_new = existing is None
    opportunity = existing or Opportunity(
        workspace_id=site.workspace_id,
        site_id=site.id,
        dedupe_key=dedupe_key,
        type=opportunity_type,
        status=OPP_NEW,
        first_seen_run_id=run.id,
    )
    if is_new:
        session.add(opportunity)
    opportunity.kind = "diagnosis"
    opportunity.type = opportunity_type
    opportunity.page_id = page.id
    opportunity.page_url = page.url
    opportunity.title = title
    opportunity.recommended_action = ACTION_METADATA if "metadata" in opportunity_type else ACTION_TECHNICAL
    opportunity.recommendation_detail = _recommendation_detail(opportunity_type, opportunity.recommended_action)
    opportunity.reason_codes = reason_codes
    opportunity.explanation = explanation
    opportunity.score = None
    opportunity.score_display = None
    opportunity.score_components = {
        "note": "Technical diagnosis detected by crawl; deliberately not given a data-driven score."
    }
    opportunity.is_provisional = False
    opportunity.confidence = "crawl_observed"
    opportunity.requires_review = False
    opportunity.rule_version = run.rule_version
    opportunity.data_source = "live_crawl"
    opportunity.last_run_id = run.id
    opportunity.last_evaluated_at = utcnow()
    session.flush()
    if evidence:
        session.add(
            OpportunityEvidence(
                workspace_id=site.workspace_id,
                opportunity_id=opportunity.id,
                run_id=run.id,
                kind="crawl_finding",
                label="Crawl finding",
                value=evidence,
                source="live_crawl",
            )
        )
    return is_new


def _close_resolved(session: Session, site: Site, run: OpportunityRun, seen_keys: set[str]) -> int:
    """Items not re-detected this run keep their history but are marked resolved."""
    rows = list(
        session.execute(
            select(Opportunity).where(
                Opportunity.site_id == site.id,
                Opportunity.workspace_id == site.workspace_id,
                Opportunity.status.in_((OPP_NEW,)),
                Opportunity.last_run_id != run.id,
            )
        ).scalars()
    )
    closed = 0
    for row in rows:
        if row.dedupe_key in seen_keys:
            continue
        row.status_note = (
            f"No longer detected by run {run.id} ({run.current_window_start}..{run.current_window_end}). "
            "History preserved."
        )
        row.status = OPP_DISMISSED
        row.dismissed_score = row.score
        row.status_changed_at = utcnow()
        closed += 1
    session.flush()
    return closed
