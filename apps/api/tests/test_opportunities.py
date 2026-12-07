"""Opportunity detection against the two demonstration businesses.

The headline assertion is the one the build contract calls for: the UK
accommodation business excludes London, London has the **highest** observed
impressions on the site, and no London opportunity is ever produced.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from rankseo.fixtures.demo import ACCOMMODATION, VIRTUAL_OFFICE, seed_demo_workspace
from rankseo.gsc.client import final_data_through
from rankseo.intelligence.opportunities import (
    TYPE_CANNIBALISATION,
    TYPE_DUPLICATE_METADATA,
    TYPE_LOW_CTR,
    TYPE_MISSING_METADATA,
    TYPE_NEAR_PAGE_ONE,
    run_opportunity_detection,
)
from rankseo.metrics import safe_ctr, weighted_position
from rankseo.models import (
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
)


@pytest.fixture(scope="module")
def seeded(database):
    """Seed both demo businesses once and run detection for each."""
    from rankseo.db import get_session_factory

    db = get_session_factory()()
    results = {}
    try:
        for business in (ACCOMMODATION, VIRTUAL_OFFICE):
            _workspace, site = seed_demo_workspace(db, business, days=120)
            db.commit()
            outcome = run_opportunity_detection(db, site=site, trigger="test")
            db.commit()
            results[business.key] = {"site_id": site.id, "workspace_id": site.workspace_id, "outcome": outcome}
        yield results
    finally:
        db.close()


@pytest.fixture()
def db(database):
    from rankseo.db import get_session_factory

    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def _site_id(seeded, key: str) -> str:
    return seeded[key]["site_id"]


# ------------------------------------------------ the London exclusion gate
def test_london_has_the_highest_observed_demand_on_the_site(db, seeded):
    """Precondition for the exclusion test: London must genuinely lead on demand."""
    site_id = _site_id(seeded, "accommodation")
    clusters = list(
        db.execute(
            select(QueryCluster)
            .where(QueryCluster.site_id == site_id)
            .order_by(QueryCluster.impressions.desc())
            .limit(1)
        ).scalars()
    )
    assert clusters, "clusters must have been built"
    top = clusters[0]
    assert "london" in top.label.lower(), f"expected London to lead on demand, got {top.label}"
    assert top.is_excluded is True
    assert "excluded_location" in top.exclusion_reasons


def test_no_london_opportunity_is_ever_produced(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = list(db.execute(select(Opportunity).where(Opportunity.site_id == site_id)).scalars())
    assert rows, "the run must produce opportunities for the served cities"
    offenders = [
        row
        for row in rows
        if "london" in f"{row.title} {row.cluster_label or ''} {row.page_url or ''}".lower()
    ]
    assert offenders == [], f"London must be hard-blocked, found: {[o.title for o in offenders]}"


def test_excluded_queries_are_reported_with_the_matched_term(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = list(
        db.execute(
            select(ExcludedQueryLog)
            .where(ExcludedQueryLog.site_id == site_id)
            .order_by(ExcludedQueryLog.impressions.desc())
        ).scalars()
    )
    assert rows, "excluded queries must be visible to the user, not silently dropped"
    top = rows[0]
    assert "london" in top.query.lower()
    assert "excluded_location" in top.reasons
    assert "london" in top.matched_terms
    assert top.impressions > 0


def test_excluded_service_queries_are_blocked_too(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    reasons = {
        reason
        for row in db.execute(
            select(ExcludedQueryLog).where(ExcludedQueryLog.site_id == site_id)
        ).scalars()
        for reason in row.reasons
    }
    assert "excluded_service" in reasons


def test_served_cities_do_produce_opportunities(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    labels = " ".join(
        (row.cluster_label or "")
        for row in db.execute(select(Opportunity).where(Opportunity.site_id == site_id)).scalars()
    ).lower()
    assert "manchester" in labels
    assert "leeds" in labels


# ------------------------------------------------ the Bangalore virtual office
def test_bangalore_business_rejects_other_indian_cities(db, seeded):
    site_id = _site_id(seeded, "virtual_office")
    rows = list(db.execute(select(Opportunity).where(Opportunity.site_id == site_id)).scalars())
    blob = " ".join(f"{r.title} {r.cluster_label or ''}" for r in rows).lower()
    for city in ("mumbai", "delhi", "hyderabad", "pune"):
        assert city not in blob, f"{city} is excluded but appeared in an opportunity"
    assert "bangalore" in blob or "bengaluru" in blob


def test_bengaluru_synonym_is_treated_as_served(db, seeded):
    site_id = _site_id(seeded, "virtual_office")
    excluded = {
        row.query.lower()
        for row in db.execute(
            select(ExcludedQueryLog).where(ExcludedQueryLog.site_id == site_id)
        ).scalars()
    }
    assert not any("bengaluru" in query for query in excluded)
    assert any("mumbai" in query for query in excluded)


def test_gst_registration_cluster_is_commercial_or_transactional(db, seeded):
    site_id = _site_id(seeded, "virtual_office")
    clusters = [
        row
        for row in db.execute(select(QueryCluster).where(QueryCluster.site_id == site_id)).scalars()
        if "gst" in row.label.lower()
    ]
    assert clusters
    assert any(row.intent in ("commercial", "transactional", "local") for row in clusters)


# ------------------------------------------------------------ opportunity types
def test_low_ctr_opportunities_cite_a_site_baseline(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = [
        row
        for row in db.execute(
            select(Opportunity).where(
                Opportunity.site_id == site_id, Opportunity.type == TYPE_LOW_CTR
            )
        ).scalars()
    ]
    assert rows, "the fixture deliberately contains below-baseline CTR pages"
    row = rows[0]
    assert row.baseline_ctr is not None and row.baseline_ctr > 0
    assert row.baseline_sample and row.baseline_sample > 0
    assert row.ctr is not None and row.ctr < row.baseline_ctr
    assert "baseline" in row.explanation.lower()
    assert row.incremental_clicks_estimate is not None


def test_near_page_one_is_labelled_a_heuristic(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = [
        row
        for row in db.execute(
            select(Opportunity).where(
                Opportunity.site_id == site_id, Opportunity.type == TYPE_NEAR_PAGE_ONE
            )
        ).scalars()
    ]
    assert rows
    row = rows[0]
    assert 8.0 <= row.avg_position <= 20.0
    assert "heuristic" in row.explanation.lower()
    assert "not by any google rule" in row.explanation.lower()


def test_technical_diagnoses_carry_no_data_driven_score(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = [
        row
        for row in db.execute(
            select(Opportunity).where(
                Opportunity.site_id == site_id,
                Opportunity.type.in_((TYPE_MISSING_METADATA, TYPE_DUPLICATE_METADATA)),
            )
        ).scalars()
    ]
    assert rows, "the fixture has a page with no meta description and a duplicated title"
    for row in rows:
        assert row.kind == "diagnosis"
        assert row.score is None
        assert row.score_display is None
        assert row.confidence == "crawl_observed"


def test_cannibalisation_requires_review_and_is_not_a_diagnosis_of_fault(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = [
        row
        for row in db.execute(
            select(Opportunity).where(
                Opportunity.site_id == site_id, Opportunity.type == TYPE_CANNIBALISATION
            )
        ).scalars()
    ]
    assert rows, "the fixture has two Manchester URLs competing for one cluster"
    row = rows[0]
    assert row.requires_review is True
    assert row.score is None
    assert "candidate for review, not a confirmed diagnosis" in row.explanation


def test_every_scored_opportunity_has_evidence_and_a_reason(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rows = list(
        db.execute(
            select(Opportunity).where(
                Opportunity.site_id == site_id, Opportunity.kind == "opportunity"
            )
        ).scalars()
    )
    assert rows
    for row in rows:
        assert row.reason_codes, f"{row.title} has no reason codes"
        assert row.explanation.strip(), f"{row.title} has no explanation"
        assert row.score_components, f"{row.title} has no score breakdown"
        evidence = list(
            db.execute(
                select(OpportunityEvidence).where(OpportunityEvidence.opportunity_id == row.id)
            ).scalars()
        )
        assert evidence, f"{row.title} has no stored evidence"
        kinds = {item.kind for item in evidence}
        assert "score_breakdown" in kinds
        assert "observed_performance" in kinds


def test_score_components_sum_to_the_stored_score(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    row = db.execute(
        select(Opportunity)
        .where(Opportunity.site_id == site_id, Opportunity.score.isnot(None))
        .order_by(Opportunity.score.desc())
        .limit(1)
    ).scalar_one()
    components = row.score_components["components"]
    contributions = [
        c["contribution"] for c in components.values() if c["contribution"] is not None
    ]
    covered_weight = sum(c["weight"] for c in components.values() if c["value"] is not None)
    assert sum(contributions) / covered_weight == pytest.approx(row.score, abs=0.01)
    assert row.score_display == round(row.score)


def test_windows_are_complete_and_recorded(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    run = db.execute(
        select(OpportunityRun)
        .where(OpportunityRun.site_id == site_id)
        .order_by(OpportunityRun.started_at.desc())
        .limit(1)
    ).scalar_one()
    assert run.window_days == 28
    assert (run.current_window_end - run.current_window_start).days == 27
    assert (run.prior_window_end - run.prior_window_start).days == 27
    assert run.prior_window_end < run.current_window_start
    assert run.current_window_end <= final_data_through()
    assert run.coverage["coverage_caveat"]
    assert run.ctr_baselines["site_impressions"] > 0


def test_ctr_baselines_report_their_sample_sizes(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    run = db.execute(
        select(OpportunityRun)
        .where(OpportunityRun.site_id == site_id)
        .order_by(OpportunityRun.started_at.desc())
        .limit(1)
    ).scalar_one()
    buckets = run.ctr_baselines["position_buckets"]
    assert buckets
    for stats in buckets.values():
        assert "impressions" in stats and "rows" in stats and "sufficient" in stats


def test_run_records_the_rule_version_and_weights(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    run = db.execute(
        select(OpportunityRun)
        .where(OpportunityRun.site_id == site_id)
        .order_by(OpportunityRun.started_at.desc())
        .limit(1)
    ).scalar_one()
    assert run.rule_version
    assert run.weights == {
        "demand": 0.20,
        "relevance": 0.30,
        "intent": 0.25,
        "opportunity": 0.15,
        "trend": 0.10,
    }


def test_impressions_caveat_is_attached_to_the_run(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    run = db.execute(
        select(OpportunityRun)
        .where(OpportunityRun.site_id == site_id)
        .order_by(OpportunityRun.started_at.desc())
        .limit(1)
    ).scalar_one()
    assert "anonymised" in run.coverage["coverage_caveat"]


def test_cluster_metrics_match_the_underlying_rows(db, seeded):
    """A cluster's CTR and position must be recomputed, not averaged."""
    site_id = _site_id(seeded, "accommodation")
    cluster = db.execute(
        select(QueryCluster)
        .where(QueryCluster.site_id == site_id, QueryCluster.is_excluded.is_(False))
        .order_by(QueryCluster.impressions.desc())
        .limit(1)
    ).scalar_one()
    hashes = [
        row.query_hash
        for row in db.execute(
            select(ClusterMember).where(ClusterMember.cluster_id == cluster.id)
        ).scalars()
    ]
    totals = db.execute(
        select(
            func.sum(SearchPageQueryDaily.clicks),
            func.sum(SearchPageQueryDaily.impressions),
            func.sum(SearchPageQueryDaily.sum_top_position),
        ).where(
            SearchPageQueryDaily.site_id == site_id,
            SearchPageQueryDaily.query_hash.in_(hashes),
            SearchPageQueryDaily.date >= cluster.window_start,
            SearchPageQueryDaily.date <= cluster.window_end,
        )
    ).first()
    clicks, impressions, sum_pos = int(totals[0] or 0), int(totals[1] or 0), float(totals[2] or 0.0)
    assert cluster.impressions == impressions
    assert cluster.clicks == clicks
    assert cluster.ctr == pytest.approx(safe_ctr(clicks, impressions))
    assert cluster.avg_position == pytest.approx(weighted_position(sum_pos, impressions))


# ----------------------------------------------------------- idempotency
def test_recomputation_is_idempotent(db, seeded):
    """Re-running detection on unchanged data must not duplicate anything."""
    site_id = _site_id(seeded, "accommodation")
    from rankseo.models import Site

    site = db.get(Site, site_id)

    before = db.execute(
        select(func.count(Opportunity.id)).where(Opportunity.site_id == site_id)
    ).scalar_one()
    before_clusters = db.execute(
        select(func.count(QueryCluster.id)).where(QueryCluster.site_id == site_id)
    ).scalar_one()

    outcome = run_opportunity_detection(db, site=site, trigger="test-repeat")
    db.commit()

    after = db.execute(
        select(func.count(Opportunity.id)).where(Opportunity.site_id == site_id)
    ).scalar_one()
    after_clusters = db.execute(
        select(func.count(QueryCluster.id)).where(QueryCluster.site_id == site_id)
    ).scalar_one()

    assert after == before, "a repeat run must update in place, not duplicate"
    assert after_clusters == before_clusters
    assert outcome.created == 0
    assert outcome.updated > 0


def test_repeat_run_keeps_scores_stable(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    from rankseo.models import Site

    site = db.get(Site, site_id)
    before = {
        row.dedupe_key: row.score
        for row in db.execute(select(Opportunity).where(Opportunity.site_id == site_id)).scalars()
    }
    run_opportunity_detection(db, site=site, trigger="test-stability")
    db.commit()
    after = {
        row.dedupe_key: row.score
        for row in db.execute(select(Opportunity).where(Opportunity.site_id == site_id)).scalars()
    }
    assert set(before) == set(after)
    for key, score in before.items():
        if score is None:
            assert after[key] is None
        else:
            assert after[key] == pytest.approx(score), f"{key} score drifted between runs"


def test_evidence_is_replaced_not_accumulated_per_run(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    from rankseo.models import Site

    site = db.get(Site, site_id)
    row = db.execute(
        select(Opportunity).where(
            Opportunity.site_id == site_id, Opportunity.kind == "opportunity"
        ).limit(1)
    ).scalar_one()
    before = db.execute(
        select(func.count(OpportunityEvidence.id)).where(
            OpportunityEvidence.opportunity_id == row.id
        )
    ).scalar_one()
    run_opportunity_detection(db, site=site, trigger="test-evidence")
    db.commit()
    after = db.execute(
        select(func.count(OpportunityEvidence.id)).where(
            OpportunityEvidence.opportunity_id == row.id
        )
    ).scalar_one()
    assert after <= before * 2, "evidence must not grow without bound across runs"


def test_dismissed_items_are_not_reopened_without_material_new_evidence(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    from rankseo.models import Site

    site = db.get(Site, site_id)
    row = db.execute(
        select(Opportunity)
        .where(Opportunity.site_id == site_id, Opportunity.kind == "opportunity")
        .order_by(Opportunity.score.desc())
        .limit(1)
    ).scalar_one()
    row.status = OPP_DISMISSED
    row.dismissed_score = row.score
    db.commit()
    key = row.dedupe_key

    run_opportunity_detection(db, site=site, trigger="test-dismissed")
    db.commit()
    db.expire_all()

    reloaded = db.execute(
        select(Opportunity).where(Opportunity.site_id == site_id, Opportunity.dedupe_key == key)
    ).scalar_one()
    assert reloaded.status == OPP_DISMISSED, "the same evidence must not re-open a dismissed item"
    assert reloaded.reopen_count == 0

    # Restore for other tests in the module.
    reloaded.status = OPP_NEW
    reloaded.dismissed_score = None
    db.commit()


# ---------------------------------------------------------- insufficient data
def test_a_site_with_no_search_data_produces_only_technical_diagnoses(db, database):
    from rankseo.models import Site, Workspace

    workspace = Workspace(name="Empty tenant", slug="empty-tenant-opps", kind="live")
    db.add(workspace)
    db.flush()
    site = Site(
        workspace_id=workspace.id,
        name="Empty site",
        origin="https://empty.test",
        url_prefix="https://empty.test/",
        property_key="https://empty.test/",
        is_verified=True,
        authorisation_confirmed=True,
    )
    db.add(site)
    db.flush()
    db.add(
        Page(
            workspace_id=workspace.id,
            site_id=site.id,
            url="https://empty.test/a",
            url_path="/a",
            status_code=200,
            title=None,
            meta_description=None,
            crawl_eligible=True,
        )
    )
    db.commit()

    outcome = run_opportunity_detection(db, site=site, trigger="test-empty")
    db.commit()

    rows = list(db.execute(select(Opportunity).where(Opportunity.site_id == site.id)).scalars())
    assert rows, "a missing title is still reported"
    assert all(row.kind == "diagnosis" for row in rows)
    assert all(row.score is None for row in rows)
    assert outcome.run.coverage["query_rows_current"] == 0
    assert "no_search_data" in outcome.notes


def test_low_volume_queries_are_not_scored(db, database):
    """A handful of impressions must not generate a confident recommendation."""
    from rankseo.gsc.ingest import DailyRow, ingest_page_query_daily
    from rankseo.models import BusinessProfile, Site, Workspace

    workspace = Workspace(name="Sparse tenant", slug="sparse-tenant-opps", kind="live")
    db.add(workspace)
    db.flush()
    site = Site(
        workspace_id=workspace.id,
        name="Sparse site",
        origin="https://sparse.test",
        url_prefix="https://sparse.test/",
        property_key="https://sparse.test/",
        is_verified=True,
        authorisation_confirmed=True,
    )
    db.add(site)
    db.flush()
    db.add(
        BusinessProfile(
            workspace_id=workspace.id,
            site_id=site.id,
            business_name="Sparse Co",
            served_services=["widgets"],
            served_cities=["Leeds"],
        )
    )
    db.add(
        Page(
            workspace_id=workspace.id,
            site_id=site.id,
            url="https://sparse.test/widgets",
            url_path="/widgets",
            status_code=200,
            title="Widgets in Leeds | Sparse Co",
            meta_description="Widgets in Leeds, delivered next day with a two year warranty included.",
            h1="Widgets in Leeds",
            visible_text_excerpt="We sell widgets in Leeds.",
            inferred_indexable=True,
            is_canonical_self=True,
            crawl_eligible=True,
        )
    )
    db.flush()

    final = final_data_through()
    rows = [
        DailyRow(
            date=final - timedelta(days=offset),
            clicks=0,
            impressions=1,
            sum_top_position=12.0,
            page_url="https://sparse.test/widgets",
            query="widgets leeds",
            device="mobile",
        )
        for offset in range(3)
    ]
    ingest_page_query_daily(
        db, site=site, rows=rows, source="fixture", import_id=None, final_through=final
    )
    db.commit()

    run_opportunity_detection(db, site=site, trigger="test-sparse")
    db.commit()

    scored = list(
        db.execute(
            select(Opportunity).where(
                Opportunity.site_id == site.id, Opportunity.kind == "opportunity"
            )
        ).scalars()
    )
    assert scored == [], "3 impressions is below the scoring threshold"
