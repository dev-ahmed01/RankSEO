"""Unit tests for the deterministic metadata engine: generation, validation
and scoring, with no database involved.
"""

from __future__ import annotations

import pytest

from rankseo.intelligence.relevance import BusinessFacts
from rankseo.optimisation.generator import (
    GenerationContext,
    content_fingerprint,
    generate_candidates,
    match_served_location,
    match_served_service,
)
from rankseo.optimisation.scoring import (
    COMPONENT_BUSINESS_RELEVANCE,
    MetadataComponentScore,
    MetadataWeights,
    compute_metadata_score,
)
from rankseo.optimisation.validation import estimate_pixel_width, score_candidate, validate_candidate

ACCOMMODATION = BusinessFacts(
    business_name="Northgate Student Living",
    category="student accommodation",
    brand_terms=("northgate",),
    served_countries=("United Kingdom",),
    served_cities=("Manchester", "Leeds"),
    served_services=("student accommodation", "student studios"),
    excluded_locations=("London", "Croydon"),
    excluded_services=("short term holiday lets",),
)


def _context(**overrides) -> GenerationContext:
    defaults = dict(
        page_url="https://example.test/manchester/student-accommodation",
        page_title="Student Accommodation Manchester | Northgate",
        page_h1="Student accommodation in Manchester",
        page_category="location",
        business_name=ACCOMMODATION.business_name,
        facts=ACCOMMODATION,
        cluster_label="student accommodation manchester",
        cluster_head_terms=["student", "accommodation", "manchester"],
        matched_location="Manchester",
        matched_service="student accommodation",
        primary_intent="commercial",
        primary_intent_confidence=0.82,
        ctr_gap_signal=True,
    )
    defaults.update(overrides)
    return GenerationContext(**defaults)


# ------------------------------------------------------------------ generator
def test_generates_between_three_and_five_candidates_when_evidence_is_rich():
    drafts, skipped = generate_candidates(_context())
    assert 3 <= len(drafts) <= 5
    assert skipped  # some strategies are inevitably inapplicable or deduped


def test_every_candidate_title_is_unique():
    drafts, _ = generate_candidates(_context())
    titles = [d.title for d in drafts]
    assert len(titles) == len(set(titles)), "duplicate titles defeat candidate diversity"


def test_skipped_strategies_are_explained_not_silent():
    _drafts, skipped = generate_candidates(_context(matched_location=None))
    assert any("geographic_relevance" in s for s in skipped)
    assert all(":" in s for s in skipped), "every skip must carry a reason"


def test_insufficient_evidence_produces_fewer_candidates_not_invented_ones():
    """A page with almost no evidence must not be padded out to 3 candidates
    by inventing facts — it is fine, and required, to return fewer."""
    sparse_facts = BusinessFacts(business_name="Sparse Co")
    drafts, skipped = generate_candidates(
        GenerationContext(
            page_url="https://example.test/x", page_title=None, page_h1=None, page_category="other",
            business_name="Sparse Co", facts=sparse_facts, cluster_label=None, cluster_head_terms=[],
            matched_location=None, matched_service=None, primary_intent=None, primary_intent_confidence=None,
            ctr_gap_signal=False,
        )
    )
    assert len(drafts) < 3
    assert any("insufficient evidence" in s for s in skipped)


def test_seasonal_strategy_only_fires_within_its_configured_window():
    from datetime import date

    in_window = _context(today=date(2026, 7, 1))
    out_of_window = _context(today=date(2026, 12, 1))
    drafts_in, _ = generate_candidates(in_window)
    drafts_out, skipped_out = generate_candidates(out_of_window)
    assert any(d.strategy == "seasonal_relevance" for d in drafts_in)
    assert not any(d.strategy == "seasonal_relevance" for d in drafts_out)
    assert any("seasonal_relevance" in s for s in skipped_out)


def test_verified_offer_strategy_never_invents_a_price():
    without_offer, _ = generate_candidates(_context())
    assert not any(d.strategy == "verified_price_or_offer" for d in without_offer)
    with_offer, _ = generate_candidates(
        _context(verified_offers=[{"label": "Early bird", "price": "£120/week"}])
    )
    offer_draft = next(d for d in with_offer if d.strategy == "verified_price_or_offer")
    assert "£120/week" in offer_draft.title or "£120/week" in offer_draft.description


def test_intent_clarification_only_fires_when_confidence_is_low():
    """Tests the strategy function in isolation: whether it *produces* a
    draft at all is independent of whether that draft survives the later
    priority-ordered 5-candidate cap, which is covered separately."""
    from rankseo.optimisation.generator import _intent_clarification

    assert _intent_clarification(_context(primary_intent_confidence=0.9)) is None
    assert _intent_clarification(_context(primary_intent_confidence=0.3)) is not None


def test_lower_priority_strategies_are_explicitly_cut_when_the_cap_is_reached():
    """When every strategy applies, more than 5 drafts are possible; the ones
    beyond the cap must still be named and explained, never silently
    dropped."""
    drafts, skipped = generate_candidates(
        _context(verified_offers=[{"label": "Early bird", "price": "£120/week"}])
    )
    assert len(drafts) <= 5
    assert any("candidate cap" in s for s in skipped)


def test_match_served_location_and_service_are_evidence_based():
    assert match_served_location("https://x.test/manchester/a", "Manchester page", None, ACCOMMODATION) == "Manchester"
    assert match_served_location("https://x.test/london/a", "London page", None, ACCOMMODATION) is None
    assert match_served_service("https://x.test/a", "Student Accommodation", None, ACCOMMODATION) == "student accommodation"


def test_content_fingerprint_is_stable_and_case_insensitive():
    a = content_fingerprint("Hello World", "A description.")
    b = content_fingerprint("hello world", "a description.")
    c = content_fingerprint("Hello World", "A different description.")
    assert a == b
    assert a != c


# ----------------------------------------------------------------- validation
def test_london_candidate_is_hard_rejected_even_though_it_has_the_highest_demand():
    """The core Phase 3/4 acceptance criterion applied to generated copy."""
    outcome = validate_candidate(
        title="Student Accommodation London | Northgate",
        description="Book student accommodation in London today, bills included.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is False
    assert any("london" in f.lower() for f in outcome.hard_failures)


def test_excluded_service_is_hard_rejected():
    outcome = validate_candidate(
        title="Short Term Holiday Lets Manchester",
        description="Short term holiday lets available now in Manchester.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is False


def test_served_location_and_service_pass():
    outcome = validate_candidate(
        title="Student Accommodation Manchester | Northgate",
        description="Student accommodation in Manchester with bills included.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is True


def test_fabricated_price_without_a_verified_offer_is_hard_rejected():
    outcome = validate_candidate(
        title="Student Rooms From £49/week", description="Unbeatable rooms from £49 a week.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is False
    assert any("price" in f.lower() or "offer" in f.lower() for f in outcome.hard_failures)


def test_price_backed_by_a_verified_offer_passes():
    outcome = validate_candidate(
        title="Student Rooms From £120/week", description="Student rooms from £120/week, bills included.",
        facts=ACCOMMODATION, verified_offers=[{"label": "Standard room", "price": "£120"}],
    )
    assert outcome.passed is True


def test_misleading_claim_is_hard_rejected():
    outcome = validate_candidate(
        title="Best Student Rooms", description="100% guaranteed results, the best in the world.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is False


def test_excessive_keyword_repetition_is_hard_rejected():
    outcome = validate_candidate(
        title="Rooms Rooms Rooms Rooms", description="Rooms rooms rooms rooms rooms available now.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is False


def test_html_content_is_hard_rejected():
    outcome = validate_candidate(
        title="Student Rooms <script>alert(1)</script>", description="Normal description.",
        facts=ACCOMMODATION,
    )
    assert outcome.passed is False


def test_materially_duplicate_of_existing_metadata_is_hard_rejected():
    outcome = validate_candidate(
        title="Student Accommodation Manchester", description="Student accommodation in Manchester.",
        facts=ACCOMMODATION,
        existing_title="Student Accommodation Manchester", existing_description="Student accommodation in Manchester.",
    )
    assert outcome.passed is False


def test_structured_never_mention_brand_constraint_is_enforced():
    outcome = validate_candidate(
        title="Budget Student Rooms Manchester", description="Cheap student rooms in Manchester.",
        facts=ACCOMMODATION, brand_constraints="Never mention 'budget' in any metadata.",
    )
    assert outcome.passed is False


def test_unstructured_brand_constraint_is_a_warning_not_a_hard_failure():
    outcome = validate_candidate(
        title="Student Accommodation Manchester", description="Student accommodation in Manchester.",
        facts=ACCOMMODATION, brand_constraints="Keep the tone friendly and approachable.",
    )
    assert outcome.passed is True


def test_length_outside_guideline_is_a_warning_only():
    outcome = validate_candidate(title="Hi", description="Short.", facts=ACCOMMODATION)
    assert any(f.rule_code == "title_length" and not f.passed for f in outcome.findings)
    assert outcome.passed is True  # length alone never hard-fails


def test_pixel_width_estimate_is_deterministic_and_monotonic():
    short = estimate_pixel_width("Short title")
    long = estimate_pixel_width("A very considerably longer title than the short one")
    assert short < long
    assert estimate_pixel_width("Short title") == short


# --------------------------------------------------------------------- scoring
def test_missing_business_relevance_yields_insufficient_evidence():
    components = [
        MetadataComponentScore(COMPONENT_BUSINESS_RELEVANCE, None, 0.25),
        MetadataComponentScore("search_intent_alignment", 80, 0.20),
        MetadataComponentScore("keyword_relevance", 80, 0.20),
        MetadataComponentScore("readability", 90, 0.15),
        MetadataComponentScore("verified_factual_accuracy", 100, 0.10),
        MetadataComponentScore("uniqueness", 100, 0.05),
        MetadataComponentScore("search_display_suitability", 80, 0.05),
    ]
    result = compute_metadata_score(components)
    assert result.score is None
    assert result.confidence == "insufficient_evidence"


def test_missing_non_required_component_renormalises():
    full = compute_metadata_score(
        [
            MetadataComponentScore(COMPONENT_BUSINESS_RELEVANCE, 90, 0.25),
            MetadataComponentScore("search_intent_alignment", 80, 0.20),
            MetadataComponentScore("keyword_relevance", 80, 0.20),
            MetadataComponentScore("readability", 90, 0.15),
            MetadataComponentScore("verified_factual_accuracy", 100, 0.10),
            MetadataComponentScore("uniqueness", 100, 0.05),
            MetadataComponentScore("search_display_suitability", 80, 0.05),
        ]
    )
    # Dropping two components (weight 0.20 + 0.15 = 0.35) brings coverage to
    # 65%, below the 75% confidence floor, so this must read as provisional.
    missing_two = compute_metadata_score(
        [
            MetadataComponentScore(COMPONENT_BUSINESS_RELEVANCE, 90, 0.25),
            MetadataComponentScore("search_intent_alignment", None, 0.20),
            MetadataComponentScore("keyword_relevance", 80, 0.20),
            MetadataComponentScore("readability", None, 0.15),
            MetadataComponentScore("verified_factual_accuracy", 100, 0.10),
            MetadataComponentScore("uniqueness", 100, 0.05),
            MetadataComponentScore("search_display_suitability", 80, 0.05),
        ]
    )
    assert missing_two.score is not None
    assert missing_two.coverage == pytest.approx(0.65)
    assert missing_two.is_provisional is True
    assert missing_two.coverage < full.coverage

    # A single missing component (coverage 80%) stays above the floor and
    # must NOT be marked provisional.
    missing_one = compute_metadata_score(
        [
            MetadataComponentScore(COMPONENT_BUSINESS_RELEVANCE, 90, 0.25),
            MetadataComponentScore("search_intent_alignment", None, 0.20),
            MetadataComponentScore("keyword_relevance", 80, 0.20),
            MetadataComponentScore("readability", 90, 0.15),
            MetadataComponentScore("verified_factual_accuracy", 100, 0.10),
            MetadataComponentScore("uniqueness", 100, 0.05),
            MetadataComponentScore("search_display_suitability", 80, 0.05),
        ]
    )
    assert missing_one.coverage == pytest.approx(0.80)
    assert missing_one.is_provisional is False


def test_weights_must_sum_to_one():
    with pytest.raises(ValueError):
        MetadataWeights(business_relevance=0.5).validate()


def test_weights_from_settings_round_trip():
    weights = MetadataWeights.from_settings(
        {"weights": {"business_relevance": 0.4, "search_intent_alignment": 0.3, "keyword_relevance": 0.1,
                      "readability": 0.1, "verified_factual_accuracy": 0.05, "uniqueness": 0.025,
                      "search_display_suitability": 0.025}}
    )
    assert weights.business_relevance == 0.4
    weights.validate()


def test_score_candidate_scores_intent_alignment_against_page_primary_intent():
    components = score_candidate(
        title="Compare Student Accommodation | Northgate",
        description="Compare student accommodation with Northgate.",
        facts=ACCOMMODATION, business_relevance=0.9, primary_intent="commercial",
        primary_intent_confidence=0.8, cluster_tokens=("student", "accommodation", "manchester"),
        sibling_texts=[], other_site_texts=[],
    )
    intent_component = next(c for c in components if c.name == "search_intent_alignment")
    assert intent_component.value is not None and intent_component.value > 50


def test_score_candidate_uniqueness_penalises_near_duplicate_siblings():
    text = "Student Accommodation Manchester | Northgate Student accommodation in Manchester."
    components_unique = score_candidate(
        title="Student Accommodation Manchester", description="Student accommodation in Manchester.",
        facts=ACCOMMODATION, business_relevance=0.9, primary_intent=None, primary_intent_confidence=None,
        cluster_tokens=(), sibling_texts=[], other_site_texts=[],
    )
    components_dup = score_candidate(
        title="Student Accommodation Manchester", description="Student accommodation in Manchester.",
        facts=ACCOMMODATION, business_relevance=0.9, primary_intent=None, primary_intent_confidence=None,
        cluster_tokens=(), sibling_texts=[text], other_site_texts=[],
    )
    u_unique = next(c for c in components_unique if c.name == "uniqueness").value
    u_dup = next(c for c in components_dup if c.name == "uniqueness").value
    assert u_dup < u_unique
