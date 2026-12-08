"""Phase 8: content gap detection, content decay classification, and
internal linking recommendations.

Uses the same two synthetic fixtures CLAUDE.md's acceptance gate calls
for: a student-accommodation business excluding London, and a
virtual-office business serving Bangalore - both purely synthetic.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select

from rankseo.content.decay import (
    CAUSE_INSUFFICIENT_EVIDENCE,
    CAUSE_NO_DECLINE,
    CAUSE_RANKING_DECLINE,
    CAUSE_REDUCED_DEMAND,
    CAUSE_TECHNICAL_REGRESSION,
    classify_decay,
    run_content_decay_detection,
)
from rankseo.content.gaps import detect_content_gaps
from rankseo.content.graph import page_excluded_reasons, topic_similarity
from rankseo.content.linking import detect_internal_link_opportunities
from rankseo.intelligence.relevance import BusinessFacts
from rankseo.jobs import enqueue, run_job_now
from rankseo.models import (
    JOB_SUCCEEDED,
    TECH_ISSUE_DETECTED,
    BusinessProfile,
    ClusterMember,
    ContentGapBrief,
    InternalLinkRecommendation,
    Opportunity,
    Page,
    PageLink,
    QueryCluster,
    SearchPageDaily,
    SearchPageQueryDaily,
    Site,
    TechnicalIssue,
    Workspace,
)
from rankseo.security import stable_hash
from rankseo.tasks import JOB_CONTENT_INTELLIGENCE

ORIGIN = "https://content-intel.rankseo.test"


def _seed_site(session, **profile_overrides) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Content intel fixture", slug=f"content-intel-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Content intel site", origin=ORIGIN, url_prefix=f"{ORIGIN}/",
        property_key=f"{ORIGIN}/{unique}/", is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    defaults = dict(
        workspace_id=workspace.id, site_id=site.id, business_name="Fixture Co",
        served_services=["student accommodation"], served_cities=["Manchester"],
        excluded_locations=["London"],
    )
    defaults.update(profile_overrides)
    session.add(BusinessProfile(**defaults))
    session.flush()
    return site


def _page(session, site: Site, path: str, **overrides) -> Page:
    defaults = dict(
        workspace_id=site.workspace_id, site_id=site.id, url=f"{ORIGIN}{path}", url_path=path,
        status_code=200, title=f"Title {path}", h1=f"H1 {path}", depth=1, inbound_internal_links=1,
        is_canonical_self=True, is_active=True, crawl_eligible=True, inferred_indexable=True,
    )
    defaults.update(overrides)
    page = Page(**defaults)
    session.add(page)
    session.flush()
    return page


def _cluster(session, site: Site, label: str, head_terms: list[str], *, impressions: int, is_excluded=False) -> QueryCluster:
    today = date.today()
    cluster = QueryCluster(
        workspace_id=site.workspace_id, site_id=site.id, cluster_key=stable_hash(label)[:40], label=label,
        head_terms=head_terms, impressions=impressions, clicks=max(1, impressions // 20),
        window_start=today - timedelta(days=27), window_end=today, is_excluded=is_excluded,
    )
    session.add(cluster)
    session.flush()
    session.add(
        ClusterMember(
            workspace_id=site.workspace_id, site_id=site.id, cluster_id=cluster.id, query=label,
            query_normalised=label.lower(), query_hash=stable_hash(label.lower())[:40],
            impressions=impressions, clicks=max(1, impressions // 20),
        )
    )
    session.flush()
    return cluster


def _query_daily(session, site: Site, page: Page, query: str, *, impressions: int, clicks: int = 0, days_ago_start=0, span=27):
    query_hash = stable_hash(query.lower())[:40]
    page_hash = stable_hash(page.url)[:40]
    per_day = max(1, impressions // (span + 1))
    for offset in range(span + 1):
        session.add(
            SearchPageQueryDaily(
                workspace_id=site.workspace_id, site_id=site.id, date=date.today() - timedelta(days=days_ago_start + offset),
                page_url=page.url, page_url_hash=page_hash, page_id=page.id, query=query, query_normalised=query.lower(),
                query_hash=query_hash, clicks=clicks // (span + 1), impressions=per_day, sum_top_position=per_day * 5.0,
                source="fixture", is_final=True,
            )
        )
    session.flush()


def _page_daily(session, site: Site, page: Page, *, days_ago_start: int, span: int, impressions_per_day: int, clicks_per_day: int, position: float = 5.0):
    for offset in range(span + 1):
        session.add(
            SearchPageDaily(
                workspace_id=site.workspace_id, site_id=site.id, date=date.today() - timedelta(days=days_ago_start + offset),
                page_id=page.id, page_url=page.url, page_url_hash=stable_hash(page.url)[:40],
                clicks=clicks_per_day, impressions=impressions_per_day, sum_top_position=position * impressions_per_day,
                source="fixture", is_final=True,
            )
        )
    session.flush()


# --------------------------------------------------------------- content gaps
def test_content_gap_detected_when_page_text_does_not_cover_cluster(session):
    site = _seed_site(session)
    page = _page(session, site, "/accommodation", title="Student Accommodation", h1="Student Accommodation",
                 visible_text_excerpt="We offer rooms for students.")
    cluster = _cluster(session, site, "student accommodation ensuite bills included", ["ensuite", "bills", "included"], impressions=500)
    _query_daily(session, site, page, cluster.label, impressions=500)

    outcome = detect_content_gaps(session, site=site)
    assert outcome.created == 1
    brief = session.execute(select(ContentGapBrief).where(ContentGapBrief.site_id == site.id)).scalar_one()
    assert brief.cluster_id == cluster.id
    assert brief.coverage_score < 0.45
    assert "ensuite" in brief.missing_terms or "bills" in brief.missing_terms


def test_no_gap_when_page_already_covers_the_cluster(session):
    site = _seed_site(session)
    page = _page(session, site, "/ensuite", title="Ensuite Student Accommodation With Bills Included",
                 h1="Ensuite Rooms With Bills Included", visible_text_excerpt="Ensuite rooms with bills included for students.")
    cluster = _cluster(session, site, "ensuite bills included", ["ensuite", "bills", "included"], impressions=500)
    _query_daily(session, site, page, cluster.label, impressions=500)

    outcome = detect_content_gaps(session, site=site)
    assert outcome.created == 0
    assert session.execute(select(ContentGapBrief).where(ContentGapBrief.site_id == site.id)).first() is None


def test_content_gap_skips_excluded_page_london(session):
    site = _seed_site(session)
    page = _page(session, site, "/london-rooms", title="London Student Rooms", h1="London Student Rooms")
    cluster = _cluster(session, site, "london student rooms cheap deposit", ["cheap", "deposit"], impressions=1000)
    _query_daily(session, site, page, cluster.label, impressions=1000)

    outcome = detect_content_gaps(session, site=site)
    assert outcome.skipped_excluded == 1
    assert outcome.created == 0


def test_content_gap_skips_low_impression_clusters(session):
    site = _seed_site(session)
    page = _page(session, site, "/tiny", title="Tiny Page")
    cluster = _cluster(session, site, "a rare query", ["rare"], impressions=5)
    _query_daily(session, site, page, cluster.label, impressions=5)

    outcome = detect_content_gaps(session, site=site)
    assert outcome.skipped_insufficient_evidence == 1
    assert outcome.created == 0


def test_content_gap_dedupes_on_rerun(session):
    site = _seed_site(session)
    page = _page(session, site, "/accommodation2", title="Rooms", h1="Rooms")
    cluster = _cluster(session, site, "student accommodation ensuite deposit free", ["ensuite", "deposit", "free"], impressions=500)
    _query_daily(session, site, page, cluster.label, impressions=500)

    first = detect_content_gaps(session, site=site)
    second = detect_content_gaps(session, site=site)
    assert first.created == 1
    assert second.created == 0
    assert second.updated == 1
    rows = list(session.execute(select(ContentGapBrief).where(ContentGapBrief.site_id == site.id)).scalars())
    assert len(rows) == 1


# ------------------------------------------------------------------ decay
def test_decay_insufficient_evidence_with_sparse_data(session):
    site = _seed_site(session)
    page = _page(session, site, "/sparse")
    _page_daily(session, site, page, days_ago_start=0, span=27, impressions_per_day=1, clicks_per_day=0)
    _page_daily(session, site, page, days_ago_start=28, span=27, impressions_per_day=1, clicks_per_day=0)
    finding = classify_decay(session, site=site, page=page, final_through=date.today())
    assert finding.cause == CAUSE_INSUFFICIENT_EVIDENCE


def test_decay_no_material_decline_when_stable(session):
    site = _seed_site(session)
    page = _page(session, site, "/stable")
    _page_daily(session, site, page, days_ago_start=0, span=27, impressions_per_day=40, clicks_per_day=4)
    _page_daily(session, site, page, days_ago_start=28, span=27, impressions_per_day=40, clicks_per_day=4)
    finding = classify_decay(session, site=site, page=page, final_through=date.today())
    assert finding.cause == CAUSE_NO_DECLINE


def test_decay_cause_reduced_demand(session):
    site = _seed_site(session)
    page = _page(session, site, "/demand-down")
    _page_daily(session, site, page, days_ago_start=0, span=27, impressions_per_day=20, clicks_per_day=2, position=5.0)
    _page_daily(session, site, page, days_ago_start=28, span=27, impressions_per_day=100, clicks_per_day=10, position=5.0)
    finding = classify_decay(session, site=site, page=page, final_through=date.today())
    assert finding.cause == CAUSE_REDUCED_DEMAND


def test_decay_cause_ranking_decline(session):
    site = _seed_site(session)
    page = _page(session, site, "/rank-down")
    _page_daily(session, site, page, days_ago_start=0, span=27, impressions_per_day=100, clicks_per_day=5, position=15.0)
    _page_daily(session, site, page, days_ago_start=28, span=27, impressions_per_day=100, clicks_per_day=10, position=5.0)
    finding = classify_decay(session, site=site, page=page, final_through=date.today())
    assert finding.cause == CAUSE_RANKING_DECLINE
    assert finding.position_change is not None and finding.position_change > 0


def test_decay_cause_technical_regression_cross_module(session):
    site = _seed_site(session)
    page = _page(session, site, "/broken-tech")
    _page_daily(session, site, page, days_ago_start=0, span=27, impressions_per_day=90, clicks_per_day=5, position=15.0)
    _page_daily(session, site, page, days_ago_start=28, span=27, impressions_per_day=100, clicks_per_day=10, position=5.0)
    session.add(
        TechnicalIssue(
            workspace_id=site.workspace_id, site_id=site.id, dedupe_key=f"broken_page:{page.id}",
            rule_id="broken_page", rule_version="x", category="crawling_indexing", severity="high",
            title="broke", page_id=page.id, page_url=page.url, status=TECH_ISSUE_DETECTED,
            remediation="fix it",
        )
    )
    session.flush()
    finding = classify_decay(session, site=site, page=page, final_through=date.today())
    assert finding.cause == CAUSE_TECHNICAL_REGRESSION
    assert finding.has_open_technical_issue is True


def test_run_content_decay_detection_persists_opportunities(session):
    site = _seed_site(session)
    page = _page(session, site, "/decay-persist")
    _page_daily(session, site, page, days_ago_start=0, span=27, impressions_per_day=20, clicks_per_day=2, position=5.0)
    _page_daily(session, site, page, days_ago_start=28, span=27, impressions_per_day=100, clicks_per_day=10, position=5.0)
    outcome = run_content_decay_detection(session, site=site, final_through=date.today())
    assert outcome.created == 1
    opp = session.execute(select(Opportunity).where(Opportunity.site_id == site.id, Opportunity.type == "content_decay")).scalar_one()
    assert opp.kind == "diagnosis"
    assert opp.requires_review is True
    assert opp.score is None  # a diagnosis, never a fabricated score


# --------------------------------------------------------------- linking
def test_internal_link_recommended_for_orphan_similar_page(session):
    site = _seed_site(session)
    source = _page(session, site, "/guide-ensuite", title="Ensuite Student Rooms Guide", h1="Ensuite Student Rooms Guide",
                    depth=1, inbound_internal_links=3)
    orphan = _page(session, site, "/ensuite-rooms", title="Ensuite Student Rooms", h1="Ensuite Student Rooms",
                    depth=2, inbound_internal_links=0)

    outcome = detect_internal_link_opportunities(session, site=site)
    assert outcome.created >= 1
    rec = session.execute(
        select(InternalLinkRecommendation).where(
            InternalLinkRecommendation.site_id == site.id, InternalLinkRecommendation.destination_page_id == orphan.id
        )
    ).scalar_one()
    assert rec.source_page_id == source.id
    assert rec.topic_similarity > 0


def test_internal_link_never_recommends_excluded_destination(session):
    site = _seed_site(session)
    _page(session, site, "/london-guide", title="London Student Rooms Guide", h1="London Student Rooms Guide", depth=1)
    london_orphan = _page(session, site, "/london-rooms-2", title="London Student Rooms", h1="London Student Rooms",
                           depth=2, inbound_internal_links=0)

    detect_internal_link_opportunities(session, site=site)
    rec = session.execute(
        select(InternalLinkRecommendation).where(InternalLinkRecommendation.destination_page_id == london_orphan.id)
    ).first()
    assert rec is None


def test_internal_link_never_recommends_broken_destination(session):
    site = _seed_site(session)
    _page(session, site, "/guide-2", title="Student Accommodation Guide", h1="Student Accommodation Guide", depth=1)
    broken = _page(session, site, "/broken-page", title="Student Accommodation", status_code=404, inbound_internal_links=0, depth=2)

    detect_internal_link_opportunities(session, site=site)
    rec = session.execute(
        select(InternalLinkRecommendation).where(InternalLinkRecommendation.destination_page_id == broken.id)
    ).first()
    assert rec is None


def test_internal_link_skips_pairs_that_already_link(session):
    site = _seed_site(session)
    source = _page(session, site, "/already-source", title="Ensuite Accommodation", h1="Ensuite Accommodation", depth=1)
    dest = _page(session, site, "/already-dest", title="Ensuite Accommodation Rooms", h1="Ensuite Accommodation Rooms",
                 depth=2, inbound_internal_links=0)
    session.add(
        PageLink(
            workspace_id=site.workspace_id, site_id=site.id, crawl_run_id="crawl-x",
            from_page_id=source.id, to_url=dest.url, to_page_id=dest.id, is_internal=True,
        )
    )
    session.flush()

    detect_internal_link_opportunities(session, site=site)
    rec = session.execute(
        select(InternalLinkRecommendation).where(
            InternalLinkRecommendation.source_page_id == source.id, InternalLinkRecommendation.destination_page_id == dest.id,
        )
    ).first()
    assert rec is None


def test_topic_similarity_zero_for_unrelated_pages(session):
    site = _seed_site(session)
    a = _page(session, site, "/widgets", title="Blue Widgets For Sale", h1="Blue Widgets")
    b = _page(session, site, "/contact", title="Contact Us", h1="Contact")
    assert topic_similarity(a, b) < 0.2


# ---------------------------------------------------- virtual office / Bangalore
def test_bangalore_virtual_office_gap_detected_not_excluded(session):
    site = _seed_site(
        session, business_name="Bangalore Offices Co", served_services=["virtual office"],
        served_cities=["Bangalore"], excluded_locations=["London"],
    )
    page = _page(session, site, "/virtual-office-bangalore", title="Virtual Office Bangalore", h1="Virtual Office Bangalore")
    cluster = _cluster(session, site, "virtual office bangalore gst registration address proof", ["gst", "registration", "proof"], impressions=400)
    _query_daily(session, site, page, cluster.label, impressions=400)

    facts = BusinessFacts.from_profile(site.business_profile)
    assert page_excluded_reasons(page, facts) == []

    outcome = detect_content_gaps(session, site=site)
    assert outcome.created == 1
    assert outcome.skipped_excluded == 0


# -------------------------------------------------------------- tenant isolation
def test_tenant_isolation_across_all_three_engines(session):
    site_a = _seed_site(session)
    site_b = _seed_site(session)
    page_a = _page(session, site_a, "/a-page", title="Student Accommodation Ensuite", h1="Ensuite")
    cluster_a = _cluster(session, site_a, "student accommodation ensuite extras", ["extras"], impressions=500)
    _query_daily(session, site_a, page_a, cluster_a.label, impressions=500)

    detect_content_gaps(session, site=site_a)
    assert session.execute(select(ContentGapBrief).where(ContentGapBrief.site_id == site_b.id)).first() is None

    linking_outcome_b = detect_internal_link_opportunities(session, site=site_b)
    assert linking_outcome_b.graph_stats.page_count == 0


# ------------------------------------------------- the registered job handler itself
def test_content_intelligence_job_succeeds_end_to_end(session):
    """Runs the actual registered job handler (rankseo.tasks.content_intelligence)
    through the real enqueue/run_job_now path, not just the underlying
    engine function directly - this is the path a previous version of
    this job crashed on (LinkGraphStats.__dict__ raising AttributeError
    on a slots=True dataclass) after already committing all of its real
    work, which every other test in this file bypassed by calling
    run_content_intelligence directly instead of through the job queue."""
    site = _seed_site(session)
    _page(session, site, "/one")
    _page(session, site, "/two")

    job = enqueue(session, kind=JOB_CONTENT_INTELLIGENCE, workspace_id=site.workspace_id, site_id=site.id, payload={"trigger": "test"})
    session.commit()
    result = run_job_now(job.id)

    assert result.status == JOB_SUCCEEDED, result.error
    assert isinstance(result.result["linking_graph_stats"], dict)
    assert result.result["linking_graph_stats"]["page_count"] == 2


def test_linking_stats_route_serialises_real_stats(session):
    """GET /sites/{id}/content/linking-stats through the actual route
    function - the other path that crashed on LinkGraphStats.__dict__."""
    from rankseo.api.content import get_link_graph_stats
    from rankseo.deps import Principal, SiteContext, WorkspaceContext
    from rankseo.models import User

    site = _seed_site(session)
    _page(session, site, "/one")
    _page(session, site, "/two")
    user = User(email="linkstats@example.test", email_normalised="linkstats@example.test", password_hash="x")
    session.add(user)
    session.flush()
    workspace = session.get(Workspace, site.workspace_id)
    context = SiteContext(site=site, workspace=WorkspaceContext(workspace=workspace, role="owner", principal=Principal(user=user, session=None)))

    stats = get_link_graph_stats(context, session)
    assert stats.page_count == 2
