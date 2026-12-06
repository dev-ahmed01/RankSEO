"""Opportunity scoring: the documented example, every input, boundaries and exclusions."""

from __future__ import annotations

import pytest

from rankseo.intelligence.baselines import incremental_clicks_estimate
from rankseo.intelligence.intent import (
    INTENT_COMMERCIAL,
    INTENT_INFORMATIONAL,
    INTENT_LOCAL,
    INTENT_NAVIGATIONAL,
    INTENT_TRANSACTIONAL,
)
from rankseo.intelligence.scoring import (
    COMPONENT_RELEVANCE,
    ScoreWeights,
    build_default_components,
    compute_score,
    demand_component,
    intent_component,
    near_page_one_signal,
    opportunity_component,
    relevance_component,
    score_from_component_values,
    trend_component,
)


# ----------------------------------------------------- the documented example
def test_contract_worked_example_is_exactly_84_25():
    """demand 80, relevance 95, intent 90, opportunity 75, trend 60 => 84.25 (display 84)."""
    result = score_from_component_values(
        demand=80, relevance=95, intent=90, opportunity=75, trend=60
    )
    assert result.score == pytest.approx(84.25)
    assert result.display == 84
    assert result.coverage == 1.0
    assert result.is_provisional is False
    assert result.confidence == "high"
    assert result.is_excluded is False


def test_weights_match_the_contract():
    weights = ScoreWeights()
    assert weights.as_mapping() == {
        "demand": 0.20,
        "relevance": 0.30,
        "intent": 0.25,
        "opportunity": 0.15,
        "trend": 0.10,
    }
    weights.validate()


def test_weights_must_sum_to_one():
    with pytest.raises(ValueError):
        ScoreWeights(demand=0.5, relevance=0.5, intent=0.5, opportunity=0.0, trend=0.0).validate()


def test_negative_weight_rejected():
    with pytest.raises(ValueError):
        ScoreWeights(demand=-0.1, relevance=0.4, intent=0.3, opportunity=0.2, trend=0.2).validate()


def test_weights_are_versioned():
    assert ScoreWeights().version
    custom = ScoreWeights.from_settings(
        {
            "rule_version": "custom-1",
            "weights": {
                "demand": 0.1, "relevance": 0.4, "intent": 0.2, "opportunity": 0.2, "trend": 0.1
            },
        }
    )
    assert custom.version == "custom-1"
    assert custom.relevance == 0.4
    result = score_from_component_values(
        demand=100, relevance=100, intent=100, opportunity=100, trend=100, weights=custom
    )
    assert result.weights_version == "custom-1"


# --------------------------------------------------------- hard exclusions
def test_exclusion_overrides_a_perfect_score():
    """An excluded geography beats every other signal, including a perfect 100."""
    result = score_from_component_values(
        demand=100,
        relevance=100,
        intent=100,
        opportunity=100,
        trend=100,
        exclusion_reasons=["excluded_location"],
    )
    assert result.is_excluded is True
    assert result.score == 0.0
    assert result.display == 0
    assert result.confidence == "excluded"
    assert "excluded_location" in result.exclusion_reasons
    assert "outside the score" in result.explanation


def test_exclusion_reasons_are_deduplicated_and_sorted():
    result = score_from_component_values(
        demand=50, relevance=50, intent=50, opportunity=50, trend=50,
        exclusion_reasons=["excluded_service", "excluded_location", "excluded_location"],
    )
    assert result.exclusion_reasons == ["excluded_location", "excluded_service"]


# ------------------------------------------------- missing signals are not zero
def test_missing_component_renormalises_rather_than_scoring_zero():
    with_trend = score_from_component_values(
        demand=80, relevance=90, intent=80, opportunity=70, trend=0
    )
    without_trend = score_from_component_values(
        demand=80, relevance=90, intent=80, opportunity=70, trend=None
    )
    assert without_trend.score > with_trend.score, "absent data must not act like a zero"
    assert without_trend.coverage == pytest.approx(0.9)


def test_renormalised_score_is_the_weighted_mean_of_available_components():
    result = score_from_component_values(
        demand=80, relevance=95, intent=90, opportunity=None, trend=None
    )
    expected = (0.20 * 80 + 0.30 * 95 + 0.25 * 90) / 0.75
    assert result.score == pytest.approx(expected)


def test_missing_relevance_yields_insufficient_evidence_not_a_number():
    result = score_from_component_values(
        demand=100, relevance=None, intent=100, opportunity=100, trend=100
    )
    assert result.score is None
    assert result.display is None
    assert result.confidence == "insufficient_evidence"
    assert f"missing_{COMPONENT_RELEVANCE}" in result.reason_codes


def test_no_components_at_all_is_insufficient_evidence():
    result = score_from_component_values(
        demand=None, relevance=None, intent=None, opportunity=None, trend=None
    )
    assert result.score is None
    assert result.confidence == "insufficient_evidence"


def test_low_coverage_is_marked_provisional():
    result = score_from_component_values(
        demand=None, relevance=90, intent=None, opportunity=None, trend=None
    )
    assert result.score == pytest.approx(90.0)
    assert result.is_provisional is True
    assert result.confidence == "low"
    assert "partial_coverage" in result.reason_codes


def test_requires_review_lowers_confidence_even_at_full_coverage():
    components = [
        type(
            "C", (), {"name": n, "value": 80.0, "weight": w, "available": True, "as_dict": lambda self: {}}
        )()
        for n, w in ScoreWeights().as_mapping().items()
    ]
    result = compute_score(components, requires_review=True)
    assert result.confidence == "low"
    assert result.is_provisional is True
    assert "requires_review" in result.reason_codes


# ------------------------------------------------------ bounded transforms
def test_demand_is_log_bounded_and_site_relative():
    low = demand_component(10, reference_impressions=1000)
    high = demand_component(1000, reference_impressions=1000)
    assert 0 <= low.value < high.value <= 100
    assert high.value == pytest.approx(100.0)
    assert "not total Google search volume" in low.evidence["caveat"]


def test_demand_of_zero_is_zero_not_missing():
    component = demand_component(0, reference_impressions=1000)
    assert component.value == 0.0
    assert component.available is True


def test_demand_missing_when_impressions_unknown():
    assert demand_component(None, reference_impressions=1000).available is False


def test_demand_uses_documented_fallback_reference_for_sparse_sites():
    component = demand_component(100, reference_impressions=2)
    assert component.evidence["reference_impressions"] == 1000.0


def test_demand_is_clamped_above_the_reference():
    component = demand_component(100_000, reference_impressions=100)
    assert component.value == 100.0


def test_relevance_maps_linearly():
    assert relevance_component(0.0).value == 0.0
    assert relevance_component(0.95).value == pytest.approx(95.0)
    assert relevance_component(1.0).value == 100.0
    assert relevance_component(None).available is False


@pytest.mark.parametrize(
    "intent,expected_order",
    [
        (INTENT_TRANSACTIONAL, 5),
        (INTENT_COMMERCIAL, 4),
        (INTENT_LOCAL, 3),
        (INTENT_NAVIGATIONAL, 2),
        (INTENT_INFORMATIONAL, 1),
    ],
)
def test_intent_commercial_ordering(intent, expected_order):
    values = {
        label: intent_component(label, 1.0).value
        for label in (
            INTENT_TRANSACTIONAL, INTENT_COMMERCIAL, INTENT_LOCAL, INTENT_NAVIGATIONAL,
            INTENT_INFORMATIONAL,
        )
    }
    ranked = sorted(values, key=lambda k: values[k])
    assert ranked.index(intent) + 1 == expected_order


def test_intent_confidence_discount_has_a_floor():
    confident = intent_component(INTENT_TRANSACTIONAL, 1.0).value
    unsure = intent_component(INTENT_TRANSACTIONAL, 0.0).value
    assert unsure == pytest.approx(confident * 0.6)
    assert unsure > 0


def test_intent_missing_is_unavailable():
    assert intent_component(None, 0.9).available is False


@pytest.mark.parametrize(
    "position,expected",
    [
        (1.0, 15.0),      # already strong: little metadata headroom
        (2.9, 15.0),
        (3.0, 30.0),      # ramp begins
        (7.9, 83.9),      # ramp ends just below the band
        (8.0, 100.0),     # 8-20 is the "near page one" band
        (10.0, 100.0),
        (20.0, 100.0),
        (20.1, 100.0 - 0.1 * 3.25),  # taper above the band
        (40.0, 35.0),
        (100.0, 10.0),    # floor
    ],
)
def test_near_page_one_heuristic_shape(position, expected):
    assert near_page_one_signal(position) == pytest.approx(expected, abs=0.6)


def test_near_page_one_needs_a_position():
    assert near_page_one_signal(None) is None
    assert near_page_one_signal(0) is None


def test_opportunity_combines_ctr_gap_and_position():
    component = opportunity_component(
        actual_ctr=0.01, baseline_ctr=0.05, baseline_sample=5000, avg_position=12.0
    )
    # ctr gap = (0.05-0.01)/0.05 = 0.8 -> 80; position 12 -> 100; 0.6/0.4 blend
    assert component.value == pytest.approx(80 * 0.6 + 100 * 0.4)
    assert component.evidence["baseline_sample"] == 5000


def test_opportunity_ignores_a_baseline_with_no_sample():
    component = opportunity_component(
        actual_ctr=0.01, baseline_ctr=0.05, baseline_sample=0, avg_position=12.0
    )
    assert component.evidence["ctr_signal"] is None
    assert component.value == pytest.approx(100.0)


def test_opportunity_unavailable_without_any_signal():
    component = opportunity_component(
        actual_ctr=None, baseline_ctr=None, baseline_sample=None, avg_position=None
    )
    assert component.available is False
    assert "Neither a CTR baseline" in component.note


def test_opportunity_gap_cannot_be_negative():
    component = opportunity_component(
        actual_ctr=0.20, baseline_ctr=0.05, baseline_sample=5000, avg_position=None
    )
    assert component.value == 0.0


def test_trend_is_bounded_and_centred_on_fifty():
    assert trend_component(0.0).value == pytest.approx(50.0)
    assert trend_component(0.5).value == pytest.approx(100.0)
    assert trend_component(-0.5).value == pytest.approx(0.0)
    assert trend_component(5.0).value == 100.0, "must clamp, not run away"
    assert trend_component(-5.0).value == 0.0


def test_trend_missing_when_no_prior_window():
    assert trend_component(None).available is False


def test_trend_withheld_on_a_tiny_sample():
    component = trend_component(0.9, sample_impressions=10, min_sample=50)
    assert component.available is False
    assert "Sample below 50" in component.note


# ------------------------------------------------------------- integration
def test_build_default_components_produces_all_five():
    components = build_default_components(
        impressions=500,
        reference_impressions=1000,
        relevance=0.9,
        relevance_evidence={"observed_impressions": 500},
        intent=INTENT_COMMERCIAL,
        intent_confidence=0.8,
        actual_ctr=0.01,
        baseline_ctr=0.04,
        baseline_sample=3000,
        avg_position=11.0,
        relative_change=0.2,
    )
    assert [c.name for c in components] == ["demand", "relevance", "intent", "opportunity", "trend"]
    result = compute_score(components)
    assert 0 < result.score <= 100
    assert result.coverage == 1.0
    assert result.component_map()["relevance"]["contribution"] == pytest.approx(0.30 * 90.0)


def test_score_is_clamped_to_0_100():
    result = score_from_component_values(
        demand=100, relevance=100, intent=100, opportunity=100, trend=100
    )
    assert result.score == 100.0
    low = score_from_component_values(demand=0, relevance=0, intent=0, opportunity=0, trend=0)
    assert low.score == 0.0
    assert low.display == 0


def test_explanation_names_the_rule_version_and_top_contributors():
    result = score_from_component_values(
        demand=80, relevance=95, intent=90, opportunity=75, trend=60
    )
    assert ScoreWeights().version in result.explanation
    assert "relevance" in result.explanation


# ------------------------------------------------- incremental click estimate
def test_incremental_clicks_estimate_is_conservative():
    assert incremental_clicks_estimate(impressions=1000, baseline_ctr=0.05, actual_ctr=0.01) == 40.0
    assert incremental_clicks_estimate(impressions=1000, baseline_ctr=0.01, actual_ctr=0.05) == 0.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"impressions": None, "baseline_ctr": 0.05, "actual_ctr": 0.01},
        {"impressions": 1000, "baseline_ctr": None, "actual_ctr": 0.01},
        {"impressions": 1000, "baseline_ctr": 0.05, "actual_ctr": None},
        {"impressions": 0, "baseline_ctr": 0.05, "actual_ctr": 0.01},
    ],
)
def test_incremental_clicks_estimate_is_none_without_inputs(kwargs):
    assert incremental_clicks_estimate(**kwargs) is None
