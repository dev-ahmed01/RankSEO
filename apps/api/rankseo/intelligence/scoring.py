"""Versioned, explainable opportunity scoring.

The default score is a weighted sum of five components, each already normalised
to 0..100 by a documented bounded transform:

    demand 20% | business relevance 30% | commercial intent 25%
    ranking/CTR opportunity 15% | trend 10%

    score = 0.20*demand + 0.30*relevance + 0.25*intent + 0.15*opportunity + 0.10*trend

Worked example from the build contract::

    demand 80, relevance 95, intent 90, opportunity 75, trend 60
    = 16 + 28.5 + 22.5 + 11.25 + 6
    = 84.25  (displayed as 84)

Two rules keep the number honest:

* **Hard exclusions are not part of the arithmetic.** An excluded geography or
  service forces the result to excluded with a score of 0, whatever the
  components say — a perfect 100 is still blocked.
* **A missing signal is not a zero.** If a component cannot be computed (no
  trend data, no CTR baseline) its weight is removed and the remaining weights
  are renormalised, the coverage is reported, and the score is marked
  provisional when too little of the weight is covered.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ..config import get_settings
from .intent import INTENT_COMMERCIAL_VALUE

DEFAULT_RULE_VERSION = "2026.01-v1"

COMPONENT_DEMAND = "demand"
COMPONENT_RELEVANCE = "relevance"
COMPONENT_INTENT = "intent"
COMPONENT_OPPORTUNITY = "opportunity"
COMPONENT_TREND = "trend"
COMPONENTS = (
    COMPONENT_DEMAND,
    COMPONENT_RELEVANCE,
    COMPONENT_INTENT,
    COMPONENT_OPPORTUNITY,
    COMPONENT_TREND,
)

# Minimum share of total weight that must be covered for a non-provisional score.
MIN_COVERAGE_FOR_CONFIDENT_SCORE = 0.75
# Components without which a score is meaningless.
REQUIRED_COMPONENTS = (COMPONENT_RELEVANCE,)


@dataclass(frozen=True, slots=True)
class ScoreWeights:
    version: str = DEFAULT_RULE_VERSION
    demand: float = 0.20
    relevance: float = 0.30
    intent: float = 0.25
    opportunity: float = 0.15
    trend: float = 0.10

    def as_mapping(self) -> dict[str, float]:
        return {
            COMPONENT_DEMAND: self.demand,
            COMPONENT_RELEVANCE: self.relevance,
            COMPONENT_INTENT: self.intent,
            COMPONENT_OPPORTUNITY: self.opportunity,
            COMPONENT_TREND: self.trend,
        }

    def validate(self) -> None:
        total = sum(self.as_mapping().values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Scoring weights must sum to 1.0, got {total}")
        for name, value in self.as_mapping().items():
            if value < 0:
                raise ValueError(f"Weight for '{name}' must not be negative")

    @classmethod
    def from_settings(cls, overrides: dict[str, Any] | None = None) -> ScoreWeights:
        version = get_settings().scoring_rule_version
        base = cls(version=version)
        if not overrides:
            return base
        weights = overrides.get("weights") if isinstance(overrides.get("weights"), dict) else overrides
        kwargs: dict[str, Any] = {"version": overrides.get("rule_version", version)}
        for name in COMPONENTS:
            value = weights.get(name) if isinstance(weights, dict) else None
            if isinstance(value, (int, float)):
                kwargs[name] = float(value)
        candidate = cls(**kwargs)
        candidate.validate()
        return candidate


@dataclass(slots=True)
class ComponentScore:
    name: str
    value: float | None  # 0..100, or None when unavailable
    weight: float
    evidence: dict[str, Any] = field(default_factory=dict)
    note: str = ""

    @property
    def available(self) -> bool:
        return self.value is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": None if self.value is None else round(self.value, 4),
            "weight": self.weight,
            "contribution": None if self.value is None else round(self.value * self.weight, 4),
            "evidence": self.evidence,
            "note": self.note,
        }


@dataclass(slots=True)
class ScoreResult:
    score: float | None
    display: int | None
    components: list[ComponentScore]
    weights_version: str
    coverage: float
    is_provisional: bool
    confidence: str
    is_excluded: bool = False
    exclusion_reasons: list[str] = field(default_factory=list)
    reason_codes: list[str] = field(default_factory=list)
    explanation: str = ""

    def component_map(self) -> dict[str, dict[str, Any]]:
        return {component.name: component.as_dict() for component in self.components}

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": None if self.score is None else round(self.score, 4),
            "display": self.display,
            "weights_version": self.weights_version,
            "coverage": round(self.coverage, 4),
            "is_provisional": self.is_provisional,
            "confidence": self.confidence,
            "is_excluded": self.is_excluded,
            "exclusion_reasons": self.exclusion_reasons,
            "reason_codes": self.reason_codes,
            "components": self.component_map(),
            "explanation": self.explanation,
        }


# ------------------------------------------------------- bounded transforms
def demand_component(
    impressions: int | None,
    *,
    reference_impressions: float | None = None,
    weight: float = 0.20,
) -> ComponentScore:
    """Log-bounded observed demand.

    ``impressions`` are *this site's observed Search Console impressions* for the
    cluster in the current window — never total market search volume.

    ``demand = 100 * log1p(impressions) / log1p(reference)``, clamped to 0..100.
    ``reference`` defaults to the site's high-water cluster impressions so the
    scale is site-relative; a small site is not permanently scored near zero.
    """
    if impressions is None:
        return ComponentScore(
            COMPONENT_DEMAND, None, weight, note="No impression data for this cluster in the window."
        )
    impressions = max(0, int(impressions))
    reference = float(reference_impressions or 0.0)
    if reference < 10:
        reference = 1000.0  # documented fallback for sparse sites
    value = 100.0 * math.log1p(impressions) / math.log1p(reference)
    value = max(0.0, min(100.0, value))
    return ComponentScore(
        COMPONENT_DEMAND,
        value,
        weight,
        evidence={
            "impressions": impressions,
            "reference_impressions": round(reference, 2),
            "transform": "100 * log1p(impressions) / log1p(reference)",
            "caveat": "Observed site impressions, not total Google search volume.",
        },
    )


def relevance_component(relevance: float | None, *, weight: float = 0.30, evidence: dict[str, Any] | None = None) -> ComponentScore:
    """Business relevance in [0,1] mapped linearly to 0..100."""
    if relevance is None:
        return ComponentScore(
            COMPONENT_RELEVANCE, None, weight, note="Business relevance could not be established."
        )
    value = max(0.0, min(100.0, float(relevance) * 100.0))
    return ComponentScore(COMPONENT_RELEVANCE, value, weight, evidence=evidence or {})


def intent_component(
    intent: str | None,
    confidence: float | None,
    *,
    weight: float = 0.25,
    evidence: dict[str, Any] | None = None,
) -> ComponentScore:
    """Commercial intent value, discounted by classification confidence.

    ``intent = 100 * commercial_value * (0.6 + 0.4 * confidence)``

    The floor of 0.6 keeps a confidently-irrelevant classification from being
    rewarded while stopping a low-confidence label from collapsing to zero.
    """
    if not intent:
        return ComponentScore(COMPONENT_INTENT, None, weight, note="Intent not classified.")
    commercial_value = INTENT_COMMERCIAL_VALUE.get(intent, 0.4)
    confidence = 0.5 if confidence is None else max(0.0, min(1.0, float(confidence)))
    value = 100.0 * commercial_value * (0.6 + 0.4 * confidence)
    value = max(0.0, min(100.0, value))
    payload = {
        "intent": intent,
        "commercial_value": commercial_value,
        "intent_confidence": round(confidence, 4),
        "transform": "100 * commercial_value * (0.6 + 0.4 * confidence)",
    }
    payload.update(evidence or {})
    return ComponentScore(COMPONENT_INTENT, value, weight, evidence=payload)


def opportunity_component(
    *,
    actual_ctr: float | None,
    baseline_ctr: float | None,
    baseline_sample: int | None,
    avg_position: float | None,
    weight: float = 0.15,
) -> ComponentScore:
    """Ranking / CTR headroom.

    Two independent sub-signals, each in 0..100, combined 60/40:

    ``ctr_gap``  = 100 * clamp((baseline_ctr - actual_ctr) / baseline_ctr, 0, 1)
                   — how far below the site's own cohort CTR this cluster sits.
    ``position`` = a labelled heuristic that peaks for average positions 8..20
                   ("near page one"), tapering either side.

    Returns ``None`` when neither sub-signal can be computed, rather than 0.
    """
    evidence: dict[str, Any] = {}
    parts: list[tuple[float, float]] = []

    if (
        actual_ctr is not None
        and baseline_ctr is not None
        and baseline_ctr > 0
        and (baseline_sample or 0) > 0
    ):
        gap = (baseline_ctr - actual_ctr) / baseline_ctr
        ctr_signal = 100.0 * max(0.0, min(1.0, gap))
        parts.append((ctr_signal, 0.6))
        evidence["actual_ctr"] = round(actual_ctr, 6)
        evidence["baseline_ctr"] = round(baseline_ctr, 6)
        evidence["baseline_sample"] = int(baseline_sample or 0)
        evidence["ctr_gap_ratio"] = round(gap, 6)
        evidence["ctr_signal"] = round(ctr_signal, 4)
    else:
        evidence["ctr_signal"] = None
        evidence["ctr_note"] = "No CTR baseline with a sufficient sample for this cohort."

    position_signal = near_page_one_signal(avg_position)
    if position_signal is not None:
        parts.append((position_signal, 0.4))
        evidence["avg_position"] = round(avg_position, 4) if avg_position is not None else None
        evidence["position_signal"] = round(position_signal, 4)
        evidence["position_note"] = (
            "Heuristic: average positions 8-20 are treated as 'near page one'. "
            "This is a RankSEO heuristic, not a Google rule."
        )

    if not parts:
        return ComponentScore(
            COMPONENT_OPPORTUNITY, None, weight, evidence=evidence,
            note="Neither a CTR baseline nor an average position was available.",
        )
    total_weight = sum(w for _value, w in parts)
    value = sum(value * w for value, w in parts) / total_weight
    return ComponentScore(COMPONENT_OPPORTUNITY, max(0.0, min(100.0, value)), weight, evidence=evidence)


def near_page_one_signal(avg_position: float | None) -> float | None:
    """Labelled heuristic peaking over average positions 8..20."""
    if avg_position is None or avg_position <= 0:
        return None
    position = float(avg_position)
    if position < 3:
        return 15.0  # already strong; limited metadata headroom
    if position < 8:
        # 3 -> 30, 8 -> 85 (linear)
        return 30.0 + (position - 3.0) * (55.0 / 5.0)
    if position <= 20:
        return 100.0
    if position <= 40:
        # 20 -> 100, 40 -> 35
        return 100.0 - (position - 20.0) * (65.0 / 20.0)
    if position <= 80:
        return max(10.0, 35.0 - (position - 40.0) * (25.0 / 40.0))
    return 10.0


def trend_component(
    relative_change: float | None,
    *,
    weight: float = 0.10,
    sensitivity: float = 0.5,
    sample_impressions: int | None = None,
    min_sample: int = 50,
) -> ComponentScore:
    """Demand trend proxy from two complete equal-length windows.

    ``trend = 50 + 50 * clamp(relative_change / sensitivity, -1, +1)``

    Flat demand scores 50, a +50% rise scores 100, a -50% fall scores 0. Returns
    ``None`` for a missing comparison or a sample too small to interpret, so a
    quiet query is not punished as if it had declined.
    """
    if relative_change is None:
        return ComponentScore(
            COMPONENT_TREND, None, weight,
            note="No complete prior window to compare against.",
        )
    if sample_impressions is not None and sample_impressions < min_sample:
        return ComponentScore(
            COMPONENT_TREND, None, weight,
            evidence={"sample_impressions": sample_impressions, "min_sample": min_sample},
            note=f"Sample below {min_sample} impressions; trend not interpreted.",
        )
    sensitivity = max(0.05, float(sensitivity))
    bounded = max(-1.0, min(1.0, float(relative_change) / sensitivity))
    value = 50.0 + 50.0 * bounded
    return ComponentScore(
        COMPONENT_TREND,
        max(0.0, min(100.0, value)),
        weight,
        evidence={
            "relative_change": round(float(relative_change), 6),
            "sensitivity": sensitivity,
            "transform": "50 + 50 * clamp(relative_change / sensitivity, -1, 1)",
        },
    )


# -------------------------------------------------------------- combination
def compute_score(
    components: list[ComponentScore],
    *,
    weights: ScoreWeights | None = None,
    exclusion_reasons: list[str] | None = None,
    requires_review: bool = False,
) -> ScoreResult:
    """Combine components into a 0..100 score with coverage and confidence."""
    weights = weights or ScoreWeights()
    weights.validate()
    exclusion_reasons = sorted(set(exclusion_reasons or []))

    if exclusion_reasons:
        return ScoreResult(
            score=0.0,
            display=0,
            components=components,
            weights_version=weights.version,
            coverage=0.0,
            is_provisional=False,
            confidence="excluded",
            is_excluded=True,
            exclusion_reasons=exclusion_reasons,
            reason_codes=exclusion_reasons,
            explanation=(
                "Hard business exclusion applied ("
                + ", ".join(exclusion_reasons)
                + "). Exclusions are enforced outside the score, so this cannot be recommended "
                "even with otherwise perfect signals."
            ),
        )

    available = [c for c in components if c.available]
    missing = [c.name for c in components if not c.available]
    total_weight = sum(c.weight for c in components)
    covered_weight = sum(c.weight for c in available)
    coverage = (covered_weight / total_weight) if total_weight > 0 else 0.0

    for required in REQUIRED_COMPONENTS:
        if required in missing:
            return ScoreResult(
                score=None,
                display=None,
                components=components,
                weights_version=weights.version,
                coverage=round(coverage, 4),
                is_provisional=True,
                confidence="insufficient_evidence",
                reason_codes=["insufficient_evidence", f"missing_{required}"],
                explanation=(
                    f"Insufficient evidence: the '{required}' component could not be computed, "
                    "so no score is reported. Missing signals are never scored as zero."
                ),
            )

    if covered_weight <= 0:
        return ScoreResult(
            score=None,
            display=None,
            components=components,
            weights_version=weights.version,
            coverage=0.0,
            is_provisional=True,
            confidence="insufficient_evidence",
            reason_codes=["insufficient_evidence"],
            explanation="No scoring component could be computed from the available data.",
        )

    # Renormalise over the covered weight so a missing signal is neutral.
    raw = sum((c.value or 0.0) * c.weight for c in available) / covered_weight
    score = max(0.0, min(100.0, raw))
    is_provisional = coverage < MIN_COVERAGE_FOR_CONFIDENT_SCORE or requires_review
    if coverage >= 0.95 and not requires_review:
        confidence = "high"
    elif coverage >= MIN_COVERAGE_FOR_CONFIDENT_SCORE and not requires_review:
        confidence = "medium"
    else:
        confidence = "low"

    reason_codes = [f"scored_{weights.version}"]
    if missing:
        reason_codes.append("partial_coverage")
    if requires_review:
        reason_codes.append("requires_review")

    explanation = _explain_score(score, available, missing, coverage, weights)
    return ScoreResult(
        score=score,
        display=int(round(score)),
        components=components,
        weights_version=weights.version,
        coverage=round(coverage, 4),
        is_provisional=is_provisional,
        confidence=confidence,
        reason_codes=reason_codes,
        explanation=explanation,
    )


def _explain_score(
    score: float,
    available: list[ComponentScore],
    missing: list[str],
    coverage: float,
    weights: ScoreWeights,
) -> str:
    ranked = sorted(available, key=lambda c: (c.value or 0) * c.weight, reverse=True)
    top = ", ".join(f"{c.name} {c.value:.0f} x {c.weight:.0%}" for c in ranked[:3] if c.value is not None)
    text = f"Score {score:.2f} under rules {weights.version}; largest contributions: {top}."
    if missing:
        text += (
            f" Components without data ({', '.join(sorted(missing))}) were excluded and the remaining "
            f"weights renormalised; coverage {coverage:.0%}."
        )
    return text


def build_default_components(
    *,
    impressions: int | None,
    reference_impressions: float | None,
    relevance: float | None,
    relevance_evidence: dict[str, Any] | None,
    intent: str | None,
    intent_confidence: float | None,
    actual_ctr: float | None,
    baseline_ctr: float | None,
    baseline_sample: int | None,
    avg_position: float | None,
    relative_change: float | None,
    weights: ScoreWeights | None = None,
) -> list[ComponentScore]:
    weights = weights or ScoreWeights()
    return [
        demand_component(impressions, reference_impressions=reference_impressions, weight=weights.demand),
        relevance_component(relevance, weight=weights.relevance, evidence=relevance_evidence),
        intent_component(intent, intent_confidence, weight=weights.intent),
        opportunity_component(
            actual_ctr=actual_ctr,
            baseline_ctr=baseline_ctr,
            baseline_sample=baseline_sample,
            avg_position=avg_position,
            weight=weights.opportunity,
        ),
        trend_component(relative_change, weight=weights.trend, sample_impressions=impressions),
    ]


def score_from_component_values(
    *,
    demand: float | None,
    relevance: float | None,
    intent: float | None,
    opportunity: float | None,
    trend: float | None,
    weights: ScoreWeights | None = None,
    exclusion_reasons: list[str] | None = None,
) -> ScoreResult:
    """Score directly from pre-computed 0..100 component values (used by tests)."""
    weights = weights or ScoreWeights()
    mapping = weights.as_mapping()
    components = [
        ComponentScore(COMPONENT_DEMAND, demand, mapping[COMPONENT_DEMAND]),
        ComponentScore(COMPONENT_RELEVANCE, relevance, mapping[COMPONENT_RELEVANCE]),
        ComponentScore(COMPONENT_INTENT, intent, mapping[COMPONENT_INTENT]),
        ComponentScore(COMPONENT_OPPORTUNITY, opportunity, mapping[COMPONENT_OPPORTUNITY]),
        ComponentScore(COMPONENT_TREND, trend, mapping[COMPONENT_TREND]),
    ]
    return compute_score(components, weights=weights, exclusion_reasons=exclusion_reasons)
