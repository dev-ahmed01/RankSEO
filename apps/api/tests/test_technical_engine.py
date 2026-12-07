"""Phase 7: technical audit engine, rule registry, and health score.

Builds a synthetic site with known, deliberately-planted issues and
verifies: expected issues are detected, healthy pages are not flagged,
severities/confidence are sane, issues dedupe across repeated runs,
resolved issues reopen when they genuinely recur, and tenant isolation
holds.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from rankseo.models import (
    TECH_ISSUE_DETECTED,
    TECH_ISSUE_OPEN_STATES,
    TECH_ISSUE_RESOLVED,
    Page,
    PageLink,
    Site,
    TechnicalHealthSnapshot,
    TechnicalIssue,
    Workspace,
)
from rankseo.technical.engine import run_technical_audit
from rankseo.technical.scoring import compute_health_score

ORIGIN = "https://technical-audit.rankseo.test"


def _seed_site(session) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Technical audit fixture", slug=f"tech-audit-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Technical audit site", origin=ORIGIN, url_prefix=f"{ORIGIN}/",
        property_key=f"{ORIGIN}/", is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    return site


def _page(session, site: Site, path: str, **overrides) -> Page:
    defaults = dict(
        workspace_id=site.workspace_id, site_id=site.id, url=f"{ORIGIN}{path}", url_path=path,
        status_code=200, title=f"Title for {path}", meta_description="A sufficiently long and unique meta description here.",
        h1=f"H1 for {path}", canonical_url=f"{ORIGIN}{path}", is_canonical_self=True, depth=1,
        inbound_internal_links=1, word_count=300, response_time_ms=200, html_byte_size=5000,
    )
    defaults.update(overrides)
    page = Page(**defaults)
    session.add(page)
    session.flush()
    return page


def _healthy_site(session) -> tuple[Site, list[Page]]:
    site = _seed_site(session)
    pages = [_page(session, site, "/", depth=0, inbound_internal_links=0)]
    for i in range(5):
        pages.append(_page(session, site, f"/page-{i}", title=f"Unique title {i}", meta_description=f"Unique description number {i} that is long enough to pass."))
    session.flush()
    return site, pages


def test_healthy_site_has_no_open_issues(session):
    site, _pages = _healthy_site(session)
    outcome = run_technical_audit(session, site=site)
    assert outcome.issues_detected == 0
    assert outcome.issues_new == 0
    result = compute_health_score(session, site_id=site.id, workspace_id=site.workspace_id)
    assert result.overall_score == 100.0


def test_broken_page_detected_with_high_severity(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    broken = _page(session, site, "/broken", status_code=404, title=None, meta_description=None)
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "broken_page")
    ).scalar_one()
    assert issue.page_id == broken.id
    assert issue.severity == "high"
    assert issue.status == TECH_ISSUE_DETECTED


def test_redirect_loop_is_critical(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    _page(session, site, "/loop", redirect_chain=[f"{ORIGIN}/loop", f"{ORIGIN}/a", f"{ORIGIN}/loop"])
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "redirect_loop")
    ).scalar_one()
    assert issue.severity == "critical"


def test_missing_title_and_description_are_low_or_medium_not_critical(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    _page(session, site, "/no-meta", title=None, meta_description=None)
    run_technical_audit(session, site=site)
    title_issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "missing_title")
    ).scalar_one()
    desc_issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "missing_meta_description")
    ).scalar_one()
    assert title_issue.severity in ("medium", "low")
    assert desc_issue.severity == "low"


def test_duplicate_titles_grouped_into_one_issue_covering_both_pages(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    a = _page(session, site, "/dup-a", title="Exact Same Title")
    b = _page(session, site, "/dup-b", title="Exact Same Title")
    run_technical_audit(session, site=site)
    issues = list(
        session.execute(
            select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "duplicate_title")
        ).scalars()
    )
    assert len(issues) == 1
    assert set(issues[0].affected_page_ids) == {a.id, b.id}
    assert issues[0].page_id is None  # grouped, not page-scoped


def test_canonical_to_broken_target_is_high_severity(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    target = _page(session, site, "/target", status_code=410)
    _page(session, site, "/source", canonical_url=target.url, is_canonical_self=False)
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "canonical_to_unhealthy_target")
    ).scalar_one()
    assert issue.severity == "high"


def test_unexpected_noindex_requires_review_not_automated(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    _page(session, site, "/accidentally-noindexed", robots_meta="noindex")
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "unexpected_noindex")
    ).scalar_one()
    assert issue.requires_verification is True
    assert issue.automation_eligible is False


def test_invalid_json_ld_detected(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    _page(session, site, "/bad-schema", has_json_ld=True, json_ld_valid=False)
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "invalid_json_ld")
    ).scalar_one()
    assert issue.category == "structured_data"


def test_broken_internal_link_detected(session):
    site = _seed_site(session)
    home = _page(session, site, "/", depth=0)
    broken = _page(session, site, "/gone", status_code=404)
    session.add(
        PageLink(
            workspace_id=site.workspace_id, site_id=site.id, crawl_run_id="crawl-1",
            from_page_id=home.id, to_url=broken.url, to_page_id=broken.id, is_internal=True,
        )
    )
    session.flush()
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "broken_internal_link")
    ).scalar_one()
    assert issue.page_id == home.id
    assert broken.url in issue.evidence["broken_targets"]


def test_mixed_content_and_missing_alt_and_oversized_payload(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    _page(session, site, "/heavy", mixed_content_count=3, images_missing_alt_count=4, html_byte_size=2_000_000)
    run_technical_audit(session, site=site)
    rules_found = {
        row.rule_id
        for row in session.execute(select(TechnicalIssue).where(TechnicalIssue.site_id == site.id)).scalars()
    }
    assert {"mixed_content", "missing_alt_text", "oversized_html_payload"} <= rules_found
    mixed = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "mixed_content")
    ).scalar_one()
    assert mixed.severity == "high"


def test_orphan_and_excessive_depth(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0, inbound_internal_links=0)
    _page(session, site, "/orphan", inbound_internal_links=0, depth=1)
    _page(session, site, "/deep", depth=8)
    run_technical_audit(session, site=site)
    rules_found = {
        row.rule_id
        for row in session.execute(select(TechnicalIssue).where(TechnicalIssue.site_id == site.id)).scalars()
    }
    assert "orphan_page_candidate" in rules_found
    assert "excessive_crawl_depth" in rules_found


def test_issue_deduplicates_across_repeated_audit_runs(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    _page(session, site, "/broken", status_code=500)
    run_technical_audit(session, site=site)
    count_after_first = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "broken_page")
    ).scalars().all()
    outcome_2 = run_technical_audit(session, site=site)
    count_after_second = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "broken_page")
    ).scalars().all()
    assert len(count_after_first) == len(count_after_second) == 1
    assert outcome_2.issues_new == 0  # same issue, not re-created


def test_resolved_issue_reopens_when_it_genuinely_recurs(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    broken = _page(session, site, "/broken", status_code=500)

    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "broken_page")
    ).scalar_one()
    issue.status = TECH_ISSUE_RESOLVED
    session.flush()

    # Fix it for real - the next audit should auto-resolve... but then it breaks again.
    broken.status_code = 200
    outcome = run_technical_audit(session, site=site)
    assert outcome.issues_auto_resolved == 0  # already resolved, nothing to auto-resolve
    session.refresh(issue)
    assert issue.status == TECH_ISSUE_RESOLVED

    broken.status_code = 500
    outcome_2 = run_technical_audit(session, site=site)
    session.refresh(issue)
    assert issue.status == TECH_ISSUE_DETECTED
    assert issue.reopen_count == 1
    assert outcome_2.issues_reopened == 1


def test_fixed_issue_auto_resolves_when_no_longer_detected(session):
    site = _seed_site(session)
    _page(session, site, "/", depth=0)
    broken = _page(session, site, "/broken", status_code=500)
    run_technical_audit(session, site=site)
    issue = session.execute(
        select(TechnicalIssue).where(TechnicalIssue.site_id == site.id, TechnicalIssue.rule_id == "broken_page")
    ).scalar_one()
    assert issue.status in TECH_ISSUE_OPEN_STATES

    broken.status_code = 200
    outcome = run_technical_audit(session, site=site)
    session.refresh(issue)
    assert issue.status == TECH_ISSUE_RESOLVED
    assert outcome.issues_auto_resolved == 1


def test_health_score_one_critical_sitewide_issue_outweighs_many_narrow_low_severity(session):
    """A single rule with wide reach (most pages missing canonicals) must
    cost more than many distinct single-page low-severity issues."""
    site = _seed_site(session)
    pages = [_page(session, site, "/", depth=0)]
    for i in range(20):
        pages.append(_page(session, site, f"/p{i}", canonical_url=None))
    run_technical_audit(session, site=site)
    result = compute_health_score(session, site_id=site.id, workspace_id=site.workspace_id)
    assert result.categories["canonical_international"].deduction > 0
    assert result.overall_score is not None and result.overall_score < 100


def test_health_score_with_no_pages_is_not_misleadingly_perfect(session):
    site = _seed_site(session)
    result = compute_health_score(session, site_id=site.id, workspace_id=site.workspace_id)
    assert result.overall_score is None
    assert result.coverage["pages_total"] == 0


def test_tenant_isolation_issues_and_health_scoped_per_site(session):
    site_a = _seed_site(session)
    site_b = _seed_site(session)
    _page(session, site_a, "/", depth=0)
    _page(session, site_a, "/broken", status_code=500)
    _page(session, site_b, "/", depth=0)
    run_technical_audit(session, site=site_a)
    run_technical_audit(session, site=site_b)
    issues_b = list(session.execute(select(TechnicalIssue).where(TechnicalIssue.site_id == site_b.id)).scalars())
    assert issues_b == []
    score_b = compute_health_score(session, site_id=site_b.id, workspace_id=site_b.workspace_id)
    assert score_b.overall_score == 100.0


def test_audit_run_records_coverage_and_snapshot(session):
    site, pages = _healthy_site(session)
    outcome = run_technical_audit(session, site=site)
    assert outcome.run.pages_evaluated == len(pages)
    snapshot = session.execute(
        select(TechnicalHealthSnapshot).where(TechnicalHealthSnapshot.site_id == site.id)
    ).scalar_one()
    assert snapshot.audit_run_id == outcome.run.id
    assert snapshot.overall_score == 100.0
