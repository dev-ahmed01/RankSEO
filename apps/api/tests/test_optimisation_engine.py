"""Database-level and API-level tests for the Phase 4 optimisation engine:
the generation pipeline against real seeded data, the state machine, bulk
generation, and cross-tenant isolation.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from rankseo import tasks  # noqa: F401 - importing registers every job handler, incl. metadata_generation
from rankseo.fixtures.demo import ACCOMMODATION, VIRTUAL_OFFICE, seed_demo_workspace
from rankseo.intelligence.opportunities import run_opportunity_detection
from rankseo.jobs import drain
from rankseo.models import (
    OPP_ACCEPTED,
    RECOMMENDATION_APPROVED,
    RECOMMENDATION_CANCELLED,
    RECOMMENDATION_REJECTED,
    RECOMMENDATION_SCHEDULED,
    RECOMMENDATION_UNDER_REVIEW,
    MetadataCandidate,
    Opportunity,
    OptimisationApproval,
    OptimisationRecommendation,
    Page,
)
from rankseo.optimisation.recommendations import (
    BulkFilter,
    TransitionError,
    apply_transition,
    generate_for_opportunity,
    resolve_bulk_targets,
    revalidate_before_publish,
)

from .conftest import make_member, register_site


@pytest.fixture(scope="module")
def seeded(database):
    """Seed both demo businesses once, run opportunity detection, accept
    every scored opportunity (so there is something to generate metadata
    for), and generate recommendations for all of them."""
    from rankseo.db import get_session_factory

    db = get_session_factory()()
    results = {}
    try:
        for business in (ACCOMMODATION, VIRTUAL_OFFICE):
            _workspace, site = seed_demo_workspace(db, business, days=120)
            db.commit()
            run_opportunity_detection(db, site=site, trigger="test")
            db.commit()
            accepted_ids = []
            for opportunity in db.execute(
                select(Opportunity).where(
                    Opportunity.site_id == site.id, Opportunity.kind == "opportunity", Opportunity.score.isnot(None)
                )
            ).scalars():
                opportunity.status = OPP_ACCEPTED
                accepted_ids.append(opportunity.id)
            db.commit()
            generated = []
            for opp_id in accepted_ids:
                opportunity = db.get(Opportunity, opp_id)
                outcome = generate_for_opportunity(db, opportunity=opportunity, site=site)
                db.commit()
                if outcome.recommendation:
                    generated.append(outcome.recommendation.id)
            results[business.key] = {
                "site_id": site.id, "workspace_id": site.workspace_id,
                "recommendation_ids": generated,
            }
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
def test_no_generated_recommendation_ever_mentions_london(db, seeded):
    """The single most important acceptance criterion carried through to
    generated copy: London has the highest observed demand on this site and
    must never appear in anything the metadata engine proposes."""
    site_id = _site_id(seeded, "accommodation")
    recs = list(
        db.execute(select(OptimisationRecommendation).where(OptimisationRecommendation.site_id == site_id)).scalars()
    )
    assert recs, "the fixture must have produced at least one recommendation"
    candidates = list(db.execute(select(MetadataCandidate).where(MetadataCandidate.site_id == site_id)).scalars())
    assert candidates, "at least one candidate must have been generated and stored"
    offenders = [c for c in candidates if "london" in f"{c.title} {c.description}".lower()]
    assert offenders == [], f"London must never appear in generated copy, found: {[c.title for c in offenders]}"


def test_a_london_candidate_would_be_hard_rejected_if_ever_produced(db, seeded):
    """Belt and braces: even if some future strategy change caused a
    London-naming draft to be generated (e.g. a cluster literally labelled
    'student accommodation london'), validation must still catch it."""
    site_id = _site_id(seeded, "accommodation")
    from rankseo.intelligence.relevance import BusinessFacts
    from rankseo.models import BusinessProfile
    from rankseo.optimisation.validation import validate_candidate

    profile = db.execute(select(BusinessProfile).where(BusinessProfile.site_id == site_id)).scalar_one()
    facts = BusinessFacts.from_profile(profile)
    outcome = validate_candidate(
        title="Student Accommodation London | Northgate",
        description="Book student accommodation in London today.",
        facts=facts,
    )
    assert outcome.passed is False


def test_bangalore_business_recommendations_never_mention_other_cities(db, seeded):
    site_id = _site_id(seeded, "virtual_office")
    candidates = list(db.execute(select(MetadataCandidate).where(MetadataCandidate.site_id == site_id)).scalars())
    assert candidates
    blob = " ".join(f"{c.title} {c.description}" for c in candidates).lower()
    for city in ("mumbai", "delhi", "hyderabad", "pune"):
        assert city not in blob


# ------------------------------------------------------- generation quality
def test_every_recommendation_has_a_selected_candidate_or_a_failed_status(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    recs = list(db.execute(select(OptimisationRecommendation).where(OptimisationRecommendation.site_id == site_id)).scalars())
    for rec in recs:
        if rec.status == "failed":
            assert rec.selected_candidate_id is None
        else:
            assert rec.selected_candidate_id is not None, f"{rec.id} is '{rec.status}' but has no selected candidate"


def test_selected_candidate_passed_hard_validation(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    recs = list(
        db.execute(
            select(OptimisationRecommendation).where(
                OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.selected_candidate_id.isnot(None)
            )
        ).scalars()
    )
    assert recs
    for rec in recs:
        candidate = db.get(MetadataCandidate, rec.selected_candidate_id)
        assert candidate.hard_failures == [], f"selected candidate must have no hard failures: {candidate.hard_failures}"
        assert candidate.status == "selected"


def test_recommendations_carry_their_evidence_and_rule_version(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rec = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.quality_score.isnot(None)
        ).limit(1)
    ).scalar_one()
    assert rec.rule_version
    assert rec.reason.strip() != ""
    assert rec.risk_assessment.get("level") in ("low", "medium", "high")


def test_idempotent_generation_does_not_duplicate_an_active_recommendation(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    from rankseo.models import Site

    site = db.get(Site, site_id)
    rec_id = seeded["accommodation"]["recommendation_ids"][0]
    existing = db.get(OptimisationRecommendation, rec_id)
    opportunity = db.get(Opportunity, existing.opportunity_id) if existing.opportunity_id else None
    if opportunity is None:
        pytest.skip("no linked opportunity for this recommendation")
    before_count = db.execute(
        select(OptimisationRecommendation).where(OptimisationRecommendation.page_id == existing.page_id)
    ).scalars().all()
    outcome = generate_for_opportunity(db, opportunity=opportunity, site=site)
    db.commit()
    after_count = db.execute(
        select(OptimisationRecommendation).where(OptimisationRecommendation.page_id == existing.page_id)
    ).scalars().all()
    assert len(after_count) == len(before_count), "an active recommendation must not be duplicated"
    assert outcome.created is False


# ------------------------------------------------------------- state machine
def test_full_lifecycle_detected_to_retained(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rec = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.status == RECOMMENDATION_UNDER_REVIEW
        ).limit(1)
    ).scalar_one_or_none()
    if rec is None:
        pytest.skip("no under_review recommendation available")
    assert rec.status == RECOMMENDATION_UNDER_REVIEW

    apply_transition(db, rec, RECOMMENDATION_APPROVED, note="Looks good")
    assert rec.status == RECOMMENDATION_APPROVED
    apply_transition(db, rec, RECOMMENDATION_SCHEDULED, note="Scheduling for next week")
    assert rec.status == RECOMMENDATION_SCHEDULED
    apply_transition(db, rec, "published", note="Deployed")
    apply_transition(db, rec, "retained", note="Performed well")
    assert rec.status == "retained"

    approvals = list(
        db.execute(select(OptimisationApproval).where(OptimisationApproval.recommendation_id == rec.id)).scalars()
    )
    statuses_seen = [a.new_status for a in approvals]
    assert "detected" in statuses_seen
    assert "approved" in statuses_seen
    assert "retained" in statuses_seen
    db.rollback()  # don't let this mutate shared module-scoped fixture state for other tests


def test_invalid_transition_is_refused(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rec = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.status == RECOMMENDATION_UNDER_REVIEW
        ).limit(1)
    ).scalar_one_or_none()
    if rec is None:
        pytest.skip("no under_review recommendation available")
    with pytest.raises(TransitionError):
        apply_transition(db, rec, "published")  # cannot jump straight to published
    db.rollback()


def test_rejected_can_return_to_review_but_not_elsewhere(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rec = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.status == RECOMMENDATION_UNDER_REVIEW
        ).limit(1)
    ).scalar_one_or_none()
    if rec is None:
        pytest.skip("no under_review recommendation available")
    apply_transition(db, rec, RECOMMENDATION_REJECTED, note="Not a priority")
    assert rec.status == RECOMMENDATION_REJECTED
    with pytest.raises(TransitionError):
        apply_transition(db, rec, RECOMMENDATION_APPROVED)
    apply_transition(db, rec, RECOMMENDATION_UNDER_REVIEW, note="Reconsidering")
    assert rec.status == RECOMMENDATION_UNDER_REVIEW
    db.rollback()


def test_terminal_states_have_no_outbound_transitions(db, seeded):
    site_id = _site_id(seeded, "accommodation")
    rec = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.status == RECOMMENDATION_UNDER_REVIEW
        ).limit(1)
    ).scalar_one_or_none()
    if rec is None:
        pytest.skip("no under_review recommendation available")
    apply_transition(db, rec, RECOMMENDATION_CANCELLED, note="No longer needed")
    with pytest.raises(TransitionError):
        apply_transition(db, rec, RECOMMENDATION_UNDER_REVIEW)
    db.rollback()


def test_revalidation_catches_a_business_fact_that_changed_after_approval(db, seeded):
    """If the business later excludes a location the approved candidate
    names, publishing must be blocked, not silently allowed."""
    site_id = _site_id(seeded, "accommodation")
    from rankseo.models import BusinessProfile

    rec = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.site_id == site_id, OptimisationRecommendation.selected_candidate_id.isnot(None)
        ).limit(1)
    ).scalar_one()
    candidate = db.get(MetadataCandidate, rec.selected_candidate_id)
    profile = db.execute(select(BusinessProfile).where(BusinessProfile.site_id == site_id)).scalar_one()
    original_excluded = list(profile.excluded_locations)

    # Find a location word actually present in the candidate's own copy, then
    # newly exclude it, so revalidation has something real to catch.
    import re

    words = re.findall(r"[A-Za-z]{4,}", f"{candidate.title} {candidate.description}")
    candidate_word = next((w for w in words if w.lower() not in ("student", "northgate", "with")), None)
    if candidate_word is None:
        pytest.skip("no suitable word found in this candidate to exclude")
    profile.excluded_locations = [*original_excluded, candidate_word]
    db.flush()

    # Revalidation is called right before publishing, i.e. once a
    # recommendation has already been approved (and usually scheduled) — not
    # while it is still awaiting its first review.
    apply_transition(db, rec, RECOMMENDATION_APPROVED, note="Approved for test")
    apply_transition(db, rec, RECOMMENDATION_SCHEDULED, note="Scheduled for test")

    passed = revalidate_before_publish(db, rec)
    assert passed is False
    assert rec.status == "failed"
    assert rec.revalidation_passed is False

    profile.excluded_locations = original_excluded
    db.rollback()


# ------------------------------------------------------------------ targeting
def test_resolve_bulk_targets_missing_metadata(db, seeded):
    from rankseo.models import Site

    site_id = _site_id(seeded, "accommodation")
    site = db.get(Site, site_id)
    targets = resolve_bulk_targets(db, site=site, bulk_filter=BulkFilter(missing_metadata=True, limit=50))
    assert targets, "the fixture has a page with a missing meta description"


def test_resolve_bulk_targets_by_page_category(db, seeded):
    from rankseo.models import Site

    site_id = _site_id(seeded, "accommodation")
    site = db.get(Site, site_id)
    targets = resolve_bulk_targets(db, site=site, bulk_filter=BulkFilter(page_category="location", limit=50))
    assert targets
    page_ids = {p.id for p, _o in targets}
    assert len(page_ids) == len(targets)


def test_resolve_bulk_targets_excludes_london_even_via_geo_filter(db, seeded):
    """Asking for pages in 'London' must never return pages (the fixture
    has none), confirming the geo filter is evidence-based, not a guess."""
    from rankseo.models import Site

    site_id = _site_id(seeded, "accommodation")
    site = db.get(Site, site_id)
    targets = resolve_bulk_targets(db, site=site, bulk_filter=BulkFilter(geo="London", limit=50))
    assert targets == []


# ---------------------------------------------------------------- bulk job
def test_bulk_generation_job_processes_multiple_pages(db, seeded):
    from rankseo.jobs import enqueue

    site_id = _site_id(seeded, "virtual_office")
    workspace_id = seeded["virtual_office"]["workspace_id"]
    job = enqueue(
        db, kind="metadata_generation", workspace_id=workspace_id, site_id=site_id,
        payload={"missing_metadata": True, "limit": 10},
    )
    db.commit()
    executed = drain(max_jobs=5, kinds=["metadata_generation"])
    assert executed >= 1
    db.expire_all()
    from rankseo.models import JobRun

    finished = db.get(JobRun, job.id)
    assert finished.status == "succeeded"
    assert "total_targets" in finished.result


# --------------------------------------------------------------- API journey
@pytest.fixture()
def demo_workspace_with_site(owner):
    response = owner.post("/api/v1/workspaces", json={"name": "Metadata journey", "kind": "demo"})
    assert response.status_code == 201
    workspace_id = response.json()["id"]
    site = register_site(
        owner, workspace_id, name="Metadata fixture", url_prefix="https://demo-metadata.rankseo.test/"
    )
    from rankseo.db import session_scope
    from rankseo.models import Site

    with session_scope() as session:
        row = session.get(Site, site["id"])
        row.is_verified = True
        row.authorisation_confirmed = True
    return workspace_id, site["id"]


def test_profile_endpoint_requires_a_real_page(owner, demo_workspace_with_site):
    _workspace_id, site_id = demo_workspace_with_site
    response = owner.get(f"/api/v1/sites/{site_id}/pages/does-not-exist/profile")
    assert response.status_code == 404


def test_generate_endpoint_requires_a_target(owner, demo_workspace_with_site):
    _workspace_id, site_id = demo_workspace_with_site
    response = owner.post(f"/api/v1/sites/{site_id}/optimisation/generate", json={})
    assert response.status_code == 422


def test_recommendation_detail_route_returns_a_real_profile(db, owner, demo_workspace_with_site):
    """GET /sites/{id}/optimisation/recommendations/{id} through the real
    HTTP route - PageProfileOut was a plain BaseModel (no
    from_attributes=True), so get_recommendation's
    PageProfileOut.model_validate(profile_row) on a real
    PageIntelligenceProfile ORM row always raised. Confirmed by actually
    calling this route - no existing test called it before."""
    workspace_id, site_id = demo_workspace_with_site
    page = Page(
        workspace_id=workspace_id, site_id=site_id, url="https://demo-metadata.rankseo.test/plans",
        url_path="/plans", title="Plans", is_active=True, crawl_eligible=True, inferred_indexable=True,
    )
    db.add(page)
    db.commit()
    generated = owner.post(f"/api/v1/sites/{site_id}/optimisation/generate", json={"page_id": page.id, "force_new": True})
    assert generated.status_code == 200, generated.text
    recommendation_id = generated.json()["id"]

    detail = owner.get(f"/api/v1/sites/{site_id}/optimisation/recommendations/{recommendation_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["recommendation"]["id"] == recommendation_id
    assert body["profile"]["page_id"] == page.id


def test_viewer_cannot_generate_or_approve(owner, demo_workspace_with_site):
    workspace_id, site_id = demo_workspace_with_site
    viewer = make_member(owner, workspace_id, "metadata-viewer@example.test", "viewer", "ViewPass!2026x")
    response = viewer.post(f"/api/v1/sites/{site_id}/optimisation/generate", json={"page_id": "whatever"})
    assert response.status_code == 403
    response = viewer.post(f"/api/v1/sites/{site_id}/optimisation/bulk", json={"limit": 10})
    assert response.status_code == 403


def test_bulk_generate_twice_in_a_row_is_refused_not_double_queued(owner, demo_workspace_with_site):
    """Batch 2.1 hardening: bulk_generate previously had no idempotency
    key at all, so a double-click or a retried request would silently
    queue a second, fully independent bulk-generation job rather than
    being refused."""
    _workspace_id, site_id = demo_workspace_with_site
    first = owner.post(f"/api/v1/sites/{site_id}/optimisation/bulk", json={"limit": 10})
    assert first.status_code == 202, first.text
    second = owner.post(f"/api/v1/sites/{site_id}/optimisation/bulk", json={"limit": 10})
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "generation_already_running"


def test_invalid_scoring_weights_are_refused_via_api(owner, demo_workspace_with_site):
    _workspace_id, site_id = demo_workspace_with_site
    owner.put(
        f"/api/v1/sites/{site_id}/business-profile",
        json={"business_name": "Test Co", "served_services": ["widgets"]},
    )
    response = owner.put(
        f"/api/v1/sites/{site_id}/optimisation/scoring-settings",
        json={"weights": {"business_relevance": 0.9, "search_intent_alignment": 0.9, "keyword_relevance": 0.1,
                           "readability": 0.1, "verified_factual_accuracy": 0.1, "uniqueness": 0.1,
                           "search_display_suitability": 0.1}},
    )
    assert response.status_code == 422


# -------------------------------------------------------- cross-tenant (IDOR)
@pytest.fixture()
def two_tenants_with_recommendations(owner, workspace_a):
    user_b = make_member(owner, workspace_a, "meta-b-owner@example.test", "viewer", "BOwnerPass!2026x")
    response = user_b.post("/api/v1/workspaces", json={"name": "Tenant B Metadata", "kind": "live"})
    workspace_b = response.json()["id"]
    members = owner.get(f"/api/v1/workspaces/{workspace_a}/members").json()
    membership = next(m for m in members if m["user_email"] == "meta-b-owner@example.test")
    owner.delete(f"/api/v1/workspaces/{workspace_a}/members/{membership['id']}")
    user_b.login()

    site_a = register_site(owner, workspace_a, name="Site A Meta", url_prefix="https://tenant-a-meta.test/")
    site_b = register_site(user_b, workspace_b, name="Site B Meta", url_prefix="https://tenant-b-meta.test/")
    return {"owner_a": owner, "owner_b": user_b, "site_a": site_a, "site_b": site_b}


def test_cross_tenant_recommendation_list_is_empty_not_erroring(two_tenants_with_recommendations):
    data = two_tenants_with_recommendations
    response = data["owner_a"].get(f"/api/v1/sites/{data['site_b']['id']}/optimisation/recommendations")
    assert response.status_code == 404


def test_cross_tenant_profile_read_is_refused(two_tenants_with_recommendations):
    data = two_tenants_with_recommendations
    response = data["owner_a"].get(f"/api/v1/sites/{data['site_b']['id']}/pages/anything/profile")
    assert response.status_code == 404


def test_cross_tenant_generate_is_refused(two_tenants_with_recommendations):
    data = two_tenants_with_recommendations
    response = data["owner_a"].post(
        f"/api/v1/sites/{data['site_b']['id']}/optimisation/generate", json={"page_id": "whatever"}
    )
    assert response.status_code == 404


def test_cross_tenant_bulk_generate_is_refused(two_tenants_with_recommendations):
    data = two_tenants_with_recommendations
    response = data["owner_a"].post(f"/api/v1/sites/{data['site_b']['id']}/optimisation/bulk", json={"limit": 5})
    assert response.status_code == 404
