"""Query normalisation, clustering, intent classification, relevance and exclusions."""

from __future__ import annotations

import pytest

from rankseo.intelligence.cluster import QueryStat, build_clusters
from rankseo.intelligence.intent import (
    INTENT_COMMERCIAL,
    INTENT_INFORMATIONAL,
    INTENT_LOCAL,
    INTENT_NAVIGATIONAL,
    INTENT_TRANSACTIONAL,
    classify_intent,
    is_branded,
)
from rankseo.intelligence.normalise import (
    jaccard,
    normalise_query,
    phrase_in_tokens,
    similarity,
    singularise,
    term_tokens,
    tokenise,
)
from rankseo.intelligence.relevance import (
    REASON_EXCLUDED_LOCATION,
    REASON_EXCLUDED_SERVICE,
    REASON_NO_PAGE_EVIDENCE,
    REASON_UNSERVED_LOCATION,
    BusinessFacts,
    check_exclusions,
    page_eligible_for_targeting,
    score_relevance,
)


# ---------------------------------------------------------------- normalising
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  Student   Accommodation  ", "student accommodation"),
        ("Student's Accommodation!", "student's accommodation"),
        ("STUDENT ACCOMMODATION, MANCHESTER", "student accommodation manchester"),
        ("student’s flat", "student's flat"),
        ("ＳＴＵＤＥＮＴ", "student"),  # NFKC full-width
        ("student-accommodation", "student-accommodation"),
    ],
)
def test_query_normalisation(raw, expected):
    assert normalise_query(raw) == expected


def test_normalisation_of_empty_input():
    assert normalise_query("") == ""
    assert normalise_query("!!!") == ""


def test_tokenisation_drops_only_light_stopwords():
    tokens = tokenise(normalise_query("the best student accommodation in manchester"))
    assert "the" not in tokens
    assert "best" in tokens and "student" in tokens and "manchester" in tokens
    # 'in' is deliberately kept: it is a local-intent signal ("office in bangalore"),
    # and dropping it would erase that distinction.
    assert "in" in tokens


def test_intent_bearing_phrases_survive_tokenisation():
    """An aggressive stop list would destroy these intent signals."""
    assert "me" in tokenise(normalise_query("student accommodation near me"))
    assert "for" in tokenise(normalise_query("accommodation for students"))
    assert "without" in tokenise(normalise_query("student flats without deposit"))


@pytest.mark.parametrize(
    "token,expected",
    [
        ("offices", "office"), ("studios", "studio"), ("cities", "city"), ("addresses", "address"),
        ("flats", "flat"), ("gas", "gas"), ("bus", "bus"), ("analysis", "analysis"), ("is", "is"),
    ],
)
def test_conservative_singularisation(token, expected):
    assert singularise(token) == expected


def test_housing_and_house_do_not_merge():
    """No stemmer: distinct words must stay distinct."""
    assert singularise("housing") == "housing"
    assert singularise("house") == "house"


def test_similarity_is_symmetric_and_bounded():
    assert similarity("a b", "b a") == 1.0
    assert 0.0 <= similarity("student accommodation", "virtual office") < 0.2
    left = similarity("student accommodation", "student accommodation manchester")
    right = similarity("student accommodation manchester", "student accommodation")
    assert left == right
    assert 0.6 <= left <= 1.0


def test_jaccard_edge_cases():
    assert jaccard(frozenset(), frozenset({"a"})) == 0.0
    assert jaccard(frozenset({"a"}), frozenset({"a"})) == 1.0


def test_phrase_matching_is_ordered():
    tokens = tokenise(normalise_query("offices in new york city"))
    assert phrase_in_tokens(term_tokens("new york"), tokens) is True
    assert phrase_in_tokens(term_tokens("york new"), tokens) is False


# ----------------------------------------------------------------- clustering
def _stats(*pairs: tuple[str, int]) -> list[QueryStat]:
    return [QueryStat(query=q, impressions=i, clicks=0, sum_top_position=i * 10.0) for q, i in pairs]


def test_clustering_groups_lexical_variants():
    clusters = build_clusters(
        _stats(
            ("student accommodation manchester", 300),
            ("student accommodation in manchester", 120),
            ("manchester student accommodation", 90),
            ("virtual office bangalore", 200),
        ),
        geo_vocabulary=["manchester", "bangalore"],
    )
    labels = {c.label for c in clusters}
    assert "student accommodation manchester" in labels
    manchester = next(c for c in clusters if "manchester" in c.label)
    assert manchester.query_count == 3
    assert manchester.impressions == 510
    assert len(clusters) == 2


def test_clustering_keeps_different_geographies_apart():
    clusters = build_clusters(
        _stats(("virtual office bangalore", 200), ("virtual office mumbai", 180)),
        geo_vocabulary=["bangalore", "mumbai"],
    )
    assert len(clusters) == 2, "two cities must not merge into one cluster"


def test_clustering_separates_generic_from_geo_qualified():
    clusters = build_clusters(
        _stats(("virtual office", 300), ("virtual office bangalore", 200)),
        geo_vocabulary=["bangalore"],
    )
    assert len(clusters) == 2


def test_clustering_is_deterministic():
    data = _stats(
        ("student accommodation leeds", 100),
        ("student accommodation leeds city centre", 80),
        ("cheap student accommodation leeds", 60),
        ("en suite rooms leeds", 40),
    )
    first = build_clusters(data, geo_vocabulary=["leeds"])
    second = build_clusters(list(reversed(data)), geo_vocabulary=["leeds"])
    assert [(c.cluster_key, c.impressions, c.query_count) for c in first] == [
        (c.cluster_key, c.impressions, c.query_count) for c in second
    ]


def test_cluster_label_is_the_highest_impression_member():
    clusters = build_clusters(
        _stats(("student accommodation leeds", 50), ("student accommodation in leeds", 500)),
        geo_vocabulary=["leeds"],
    )
    assert clusters[0].label == "student accommodation in leeds"


def test_duplicate_queries_are_merged_before_clustering():
    clusters = build_clusters(_stats(("Student Accommodation", 100), ("student accommodation", 50)))
    assert len(clusters) == 1
    assert clusters[0].impressions == 150
    assert clusters[0].query_count == 1


def test_manual_override_pins_a_query():
    seed = build_clusters(_stats(("virtual office bangalore", 300)), geo_vocabulary=["bangalore"])
    key = seed[0].cluster_key
    clusters = build_clusters(
        _stats(("virtual office bangalore", 300), ("completely unrelated phrase", 10)),
        geo_vocabulary=["bangalore"],
        manual_overrides={"completely unrelated phrase": key},
    )
    pinned = next(c for c in clusters if c.cluster_key == key)
    assert any(m.assignment == "manual" for m in pinned.members)


def test_empty_input_produces_no_clusters():
    assert build_clusters([]) == []
    assert build_clusters(_stats(("!!!", 10))) == []


# -------------------------------------------------------------------- intent
@pytest.mark.parametrize(
    "query,expected",
    [
        ("book student accommodation manchester", INTENT_TRANSACTIONAL),
        ("cheapest student accommodation price", INTENT_COMMERCIAL),
        ("student accommodation near me", INTENT_LOCAL),
        ("what is a virtual office", INTENT_INFORMATIONAL),
        ("how to apply for student housing", INTENT_INFORMATIONAL),
        ("northgate student living", INTENT_NAVIGATIONAL),
    ],
)
def test_intent_classification(query, expected):
    result = classify_intent(
        query,
        brand_terms=["northgate student living"],
        geo_terms=["manchester"],
        service_terms=["student accommodation", "virtual office", "student housing"],
    )
    assert result.intent == expected
    assert 0.0 < result.confidence <= 0.95
    assert result.signals


def test_intent_signals_are_returned_as_evidence():
    result = classify_intent("book virtual office bangalore", geo_terms=["bangalore"], service_terms=["virtual office"])
    assert any("transactional" in signal for signal in result.signals)
    assert any("geo:bangalore" in signal for signal in result.signals)


def test_unknown_intent_for_a_bare_noun():
    result = classify_intent("xyzzy")
    assert result.intent == "unknown"
    assert result.confidence <= 0.3


def test_branded_detection_requires_configured_terms():
    assert is_branded("northgate student living", ["northgate"]) is True
    assert is_branded("student accommodation", ["northgate"]) is False
    assert is_branded("anything", []) is None, "unknown when no brand terms are configured"


# ------------------------------------------------- exclusions and relevance
ACCOMMODATION = BusinessFacts(
    business_name="Northgate Student Living",
    brand_terms=("northgate",),
    served_countries=("United Kingdom",),
    served_cities=("Manchester", "Leeds", "Liverpool"),
    served_services=("student accommodation", "student studios"),
    excluded_locations=("London", "Croydon"),
    excluded_services=("short term holiday lets",),
    synonyms={"student accommodation": ["student housing"]},
)

VIRTUAL_OFFICE = BusinessFacts(
    business_name="Lotus Workspaces",
    brand_terms=("lotus workspaces",),
    served_countries=("India",),
    served_cities=("Bangalore", "Bengaluru", "Koramangala"),
    served_services=("virtual office", "gst registration address"),
    excluded_locations=("Mumbai", "Delhi", "Hyderabad"),
    excluded_services=("coworking day pass",),
    synonyms={"bangalore": ["bengaluru"]},
)


@pytest.mark.parametrize(
    "query,reason",
    [
        ("student accommodation london", REASON_EXCLUDED_LOCATION),
        ("cheap student flats in london", REASON_EXCLUDED_LOCATION),
        ("student accommodation croydon", REASON_EXCLUDED_LOCATION),
        ("short term holiday lets manchester", REASON_EXCLUDED_SERVICE),
    ],
)
def test_accommodation_hard_exclusions(query, reason):
    check = check_exclusions(query, ACCOMMODATION)
    assert check.is_excluded is True
    assert reason in check.reasons
    assert check.matched_terms
    assert "does not serve" in check.explanation


@pytest.mark.parametrize(
    "query",
    ["student accommodation manchester", "student studios leeds", "student housing liverpool"],
)
def test_served_queries_are_not_excluded(query):
    assert check_exclusions(query, ACCOMMODATION).is_excluded is False


@pytest.mark.parametrize(
    "query,reason",
    [
        ("virtual office mumbai", REASON_EXCLUDED_LOCATION),
        ("virtual office in delhi for gst", REASON_EXCLUDED_LOCATION),
        ("coworking day pass bangalore", REASON_EXCLUDED_SERVICE),
    ],
)
def test_virtual_office_hard_exclusions(query, reason):
    check = check_exclusions(query, VIRTUAL_OFFICE)
    assert check.is_excluded is True
    assert reason in check.reasons


def test_bengaluru_synonym_is_served_not_excluded():
    assert check_exclusions("virtual office bengaluru", VIRTUAL_OFFICE).is_excluded is False


def test_londonderry_is_not_treated_as_london():
    """Exclusion matching is token-ordered, not substring, so similar names do not collide."""
    assert check_exclusions("student accommodation londonderry", ACCOMMODATION).is_excluded is False


def test_relevance_rewards_service_location_and_observed_evidence():
    result = score_relevance(
        "student accommodation manchester",
        ACCOMMODATION,
        page_title="Student Accommodation Manchester | Northgate",
        page_h1="Student accommodation in Manchester",
        page_text="Our Manchester student accommodation includes bills and broadband.",
        page_observed_impressions=500,
    )
    assert result.score > 0.8
    assert "served_service_match" in result.reasons
    assert "served_location_match" in result.reasons
    assert "observed_page_query_pair" in result.reasons
    assert result.requires_review is False
    assert "manchester" in result.explanation


def test_relevance_flags_a_page_with_no_evidence_for_review():
    result = score_relevance(
        "student accommodation sheffield",
        ACCOMMODATION,
        page_title="Contact us",
        page_h1="Contact us",
        page_text="Call our team between 9am and 6pm.",
        page_observed_impressions=0,
    )
    assert REASON_NO_PAGE_EVIDENCE in result.reasons
    assert result.requires_review is True
    assert result.score < 0.5


def test_relevance_caps_an_unserved_location_and_sends_it_to_review():
    result = score_relevance(
        "student accommodation edinburgh",
        ACCOMMODATION,
        page_title="Student Accommodation",
        page_h1="Student accommodation",
        page_text="Student accommodation across the UK.",
        page_observed_impressions=200,
    )
    assert REASON_UNSERVED_LOCATION in result.reasons
    assert result.unserved_location == "edinburgh"
    assert result.score <= 0.35
    assert result.requires_review is True
    assert "not in the verified service area" in result.explanation


def test_relevance_refuses_an_ineligible_page():
    result = score_relevance(
        "student accommodation manchester", ACCOMMODATION, page_observed_impressions=900, page_is_eligible=False
    )
    assert result.score == 0.0
    assert result.requires_review is True
    assert "page_not_eligible" in result.reasons


def test_relevance_notes_an_incomplete_business_profile():
    result = score_relevance("anything at all", BusinessFacts(), page_observed_impressions=10)
    assert "business_profile_incomplete" in result.reasons
    assert result.requires_review is True


def test_page_eligibility_rules():
    class FakePage:
        def __init__(self, **kwargs):
            self.crawl_eligible = kwargs.get("crawl_eligible", True)
            self.status_code = kwargs.get("status_code", 200)
            self.inferred_indexable = kwargs.get("inferred_indexable", True)
            self.indexability_reasons = kwargs.get("indexability_reasons", [])
            self.is_canonical_self = kwargs.get("is_canonical_self", True)

    ok, reasons = page_eligible_for_targeting(FakePage())
    assert ok is True and reasons == []

    ok, reasons = page_eligible_for_targeting(FakePage(status_code=404))
    assert ok is False and "page_http_404" in reasons

    ok, reasons = page_eligible_for_targeting(
        FakePage(inferred_indexable=False, indexability_reasons=["robots_noindex_directive"])
    )
    assert ok is False and "robots_noindex_directive" in reasons

    ok, reasons = page_eligible_for_targeting(FakePage(is_canonical_self=False))
    assert ok is False and "page_canonicalised_elsewhere" in reasons

    ok, reasons = page_eligible_for_targeting(FakePage(crawl_eligible=False))
    assert ok is False and "page_not_crawl_eligible" in reasons


def test_business_facts_from_profile_handles_none():
    facts = BusinessFacts.from_profile(None)
    assert facts.is_configured is False
    assert facts.brand_terms == ()


def test_synonym_expansion():
    assert "student housing" in ACCOMMODATION.expand("student accommodation")
    assert ACCOMMODATION.expand("unknown term") == ["unknown term"]
