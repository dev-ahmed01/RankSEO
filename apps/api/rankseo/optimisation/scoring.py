"""Metadata quality scoring.

Deliberately a sibling of ``intelligence/scoring.py``, not a reuse of it: the
two measure genuinely different things (search-opportunity value vs
candidate-copy quality) and have a different hard-exclusion semantic — an
excluded *opportunity* is still stored at score 0 for visibility in the
excluded-queries report, but a metadata candidate with a hard validation
failure is never offered as a recommendation at all (see ``validation.py``).
Keeping them separate means a change to one can never silently affect the
other.

Default weights, exactly as specified in the build contract::

    business_relevance        25%
    search_intent_alignment   20%
    keyword_relevance         20%
    readability               15%
    verified_factual_accuracy 10%
    uniqueness                 5%
    search_display_suitability 5%
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_METADATA_RULE_VERSION = "metadata-2026.01-v1"

COMPONENT_BUSINESS_RELEVANCE = "business_relevance"
COMPONENT_INTENT_ALIGNMENT = "search_intent_alignment"
COMPONENT_KEYWORD_RELEVANCE = "keyword_relevance"
COMPONENT_READABILITY = "readability"
COMPONENT_FACTUAL_ACCURACY = "verified_factual_accuracy"
COMPONENT_UNIQUENESS = "uniqueness"
COMPONENT_DISPLAY_SUITABILITY = "search_display_suitability"
METADATA_COMPONENTS = (
    COMPONENT_BUSINESS_RELEVANCE,
    COMPONENT_INTENT_ALIGNMENT,
    COMPONENT_KEYWORD_RELEVANCE,
    COMPONENT_READABILITY,
    COMPONENT_FACTUAL_ACCURACY,
    COMPONENT_UNIQUENESS,
    COMPONENT_DISPLAY_SUITABILITY,
)
# A candidate with no business-relevance evidence at all cannot be scored
# meaningfully; every other component can legitimately be unavailable.
REQUIRED_METADATA_COMPONENTS = (COMPONENT_BUSINESS_RELEVANCE,)
MIN_COVERAGE_FOR_CONFIDENT_SCORE = 0.75


@dataclass(frozen=True, slots=True)
class MetadataWeights:
    version: str = DEFAULT_METADATA_RULE_VERSION
    business_relevance: float = 0.25
    search_intent_alignment: float = 0.20
    keyword_relevance: float = 0.20
    readability: float = 0.15
    verified_factual_accuracy: float = 0.10
    uniqueness: float = 0.05
    search_display_suitability: float = 0.05

    def as_mapping(self) -> dict[str, float]:
        return {
            COMPONENT_BUSINESS_RELEVANCE: self.business_relevance,
            COMPONENT_INTENT_ALIGNMENT: self.search_intent_alignment,
            COMPONENT_KEYWORD_RELEVANCE: self.keyword_relevance,
            COMPONENT_READABILITY: self.readability,
            COMPONENT_FACTUAL_ACCURACY: self.verified_factual_accuracy,
            COMPONENT_UNIQUENESS: self.uniqueness,
            COMPONENT_DISPLAY_SUITABILITY: self.search_display_suitability,
        }

    def validate(self) -> None:
        total = sum(self.as_mapping().values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Metadata scoring weights must sum to 1.0, got {total}")
        for name, value in self.as_mapping().items():
            if value < 0:
                raise ValueError(f"Weight for '{name}' must not be negative")

    @classmethod
    def from_settings(cls, overrides: dict[str, Any] | None) -> MetadataWeights:
        if not overrides:
            return cls()
        weights = overrides.get("weights") if isinstance(overrides.get("weights"), dict) else overrides
        kwargs: dict[str, Any] = {"version": overrides.get("rule_version", DEFAULT_METADATA_RULE_VERSION)}
        field_names = {
            COMPONENT_BUSINESS_RELEVANCE: "business_relevance",
            COMPONENT_INTENT_ALIGNMENT: "search_intent_alignment",
            COMPONENT_KEYWORD_RELEVANCE: "keyword_relevance",
            COMPONENT_READABILITY: "readability",
            COMPONENT_FACTUAL_ACCURACY: "verified_factual_accuracy",
            COMPONENT_UNIQUENESS: "uniqueness",
            COMPONENT_DISPLAY_SUITABILITY: "search_display_suitability",
        }
        for key, attr in field_names.items():
            value = weights.get(key) if isinstance(weights, dict) else None
            if isinstance(value, (int, float)):
                kwargs[attr] = float(value)
        candidate = cls(**kwargs)
        candidate.validate()
        return candidate


@dataclass(slots=True)
class MetadataComponentScore:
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
class MetadataScoreResult:
    score: float | None
    display: int | None
    components: list[MetadataComponentScore]
    weights_version: str
    coverage: float
    is_provisional: bool
    confidence: str
    reason_codes: list[str] = field(default_factory=list)
    explanation: str = ""

    def component_map(self) -> dict[str, dict[str, Any]]:
        return {c.name: c.as_dict() for c in self.components}

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": None if self.score is None else round(self.score, 4),
            "display": self.display,
            "weights_version": self.weights_version,
            "coverage": round(self.coverage, 4),
            "is_provisional": self.is_provisional,
            "confidence": self.confidence,
            "reason_codes": self.reason_codes,
            "components": self.component_map(),
            "explanation": self.explanation,
        }


def compute_metadata_score(
    components: list[MetadataComponentScore], *, weights: MetadataWeights | None = None
) -> MetadataScoreResult:
    """Combine components into 0..100. Hard validation failures are handled
    entirely outside this function (see ``validation.py``): a candidate that
    fails hard validation is never scored for selection purposes at all, so
    there is no "exclusion overrides the score" branch here the way Phase 3's
    opportunity scoring has one — the override happens one layer up, before
    this function is even called for a rejected candidate.
    """
    weights = weights or MetadataWeights()
    weights.validate()

    available = [c for c in components if c.available]
    missing = [c.name for c in components if not c.available]
    total_weight = sum(c.weight for c in components)
    covered_weight = sum(c.weight for c in available)
    coverage = (covered_weight / total_weight) if total_weight > 0 else 0.0

    for required in REQUIRED_METADATA_COMPONENTS:
        if required in missing:
            return MetadataScoreResult(
                score=None,
                display=None,
                components=components,
                weights_version=weights.version,
                coverage=round(coverage, 4),
                is_provisional=True,
                confidence="insufficient_evidence",
                reason_codes=["insufficient_evidence", f"missing_{required}"],
                explanation=(
                    f"Insufficient evidence: '{required}' could not be computed, so no score is "
                    "reported. A missing signal is never scored as zero."
                ),
            )

    if covered_weight <= 0:
        return MetadataScoreResult(
            score=None, display=None, components=components, weights_version=weights.version,
            coverage=0.0, is_provisional=True, confidence="insufficient_evidence",
            reason_codes=["insufficient_evidence"],
            explanation="No scoring component could be computed from the available evidence.",
        )

    raw = sum((c.value or 0.0) * c.weight for c in available) / covered_weight
    score = max(0.0, min(100.0, raw))
    is_provisional = coverage < MIN_COVERAGE_FOR_CONFIDENT_SCORE
    confidence = "high" if coverage >= 0.95 else "medium" if coverage >= MIN_COVERAGE_FOR_CONFIDENT_SCORE else "low"
    reason_codes = [f"scored_{weights.version}"]
    if missing:
        reason_codes.append("partial_coverage")

    ranked = sorted(available, key=lambda c: (c.value or 0) * c.weight, reverse=True)
    top = ", ".join(f"{c.name} {c.value:.0f} x {c.weight:.0%}" for c in ranked[:3] if c.value is not None)
    explanation = f"Metadata quality {score:.2f} under rules {weights.version}; largest contributions: {top}."
    if missing:
        explanation += f" Components without data ({', '.join(sorted(missing))}) were excluded and the remaining weights renormalised; coverage {coverage:.0%}."

    return MetadataScoreResult(
        score=score, display=int(round(score)), components=components, weights_version=weights.version,
        coverage=round(coverage, 4), is_provisional=is_provisional, confidence=confidence,
        reason_codes=reason_codes, explanation=explanation,
    )
