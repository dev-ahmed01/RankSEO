"""The statistical decision engine's arithmetic: a plain two-proportion
z-test on click-through rate, computed with Python's standard library only
(``math.erf`` for the two-tailed p-value) — no SciPy/NumPy/statsmodels
dependency, consistent with "no paid or heavyweight runtime dependency."

Every threshold below is a documented, configurable engineering default,
never presented as a claim about what Google itself requires or guarantees.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..models import (
    DECISION_DECLINED,
    DECISION_IMPROVED,
    DECISION_INSUFFICIENT_EVIDENCE,
    DECISION_NO_MEANINGFUL_DIFFERENCE,
)
from .metrics import WindowMetrics

#: A window with fewer impressions than this is too small to draw any
#: conclusion from, regardless of how large the nominal CTR difference
#: looks — small-sample CTR ratios are extremely noisy.
MIN_IMPRESSIONS_PER_WINDOW = 100

#: The smallest absolute CTR difference (percentage points, as a fraction)
#: worth calling a real effect even if it clears the significance test —
#: guards against a statistically "significant" but practically meaningless
#: 0.1-percentage-point wobble on a very large sample.
MIN_EFFECT_SIZE_CTR = 0.005

#: 95% two-tailed. The brief's "meaningful difference" bar, not a claim
#: about Google's own standards.
Z_CRITICAL = 1.96

HIGH_CONFIDENCE_IMPRESSIONS = 1000
MEDIUM_CONFIDENCE_IMPRESSIONS = MIN_IMPRESSIONS_PER_WINDOW * 3


@dataclass(slots=True)
class StatisticalResult:
    decision: str
    effect_size: float | None = None
    z_score: float | None = None
    p_value: float | None = None
    confidence: str = "insufficient_evidence"
    notes: list[str] = field(default_factory=list)


def _confidence_for(*impressions: int) -> str:
    smallest = min(impressions)
    if smallest >= HIGH_CONFIDENCE_IMPRESSIONS:
        return "high"
    if smallest >= MEDIUM_CONFIDENCE_IMPRESSIONS:
        return "medium"
    return "low"


def _two_tailed_p(z: float) -> float:
    return 2.0 * (1.0 - 0.5 * (1.0 + math.erf(abs(z) / math.sqrt(2.0))))


def _two_proportion_se(p1: float, n1: int, p2: float, n2: int) -> float:
    pooled_clicks = p1 * n1 + p2 * n2
    pooled_n = n1 + n2
    pooled = pooled_clicks / pooled_n if pooled_n > 0 else 0.0
    variance = pooled * (1 - pooled) * (1 / n1 + 1 / n2)
    return math.sqrt(variance) if variance > 0 else 0.0


def _decide_from_effect(effect_size: float, z: float | None) -> str:
    if abs(effect_size) < MIN_EFFECT_SIZE_CTR:
        return DECISION_NO_MEANINGFUL_DIFFERENCE
    if z is None or abs(z) < Z_CRITICAL:
        return DECISION_NO_MEANINGFUL_DIFFERENCE
    return DECISION_IMPROVED if effect_size > 0 else DECISION_DECLINED


def evaluate_single_page(baseline: WindowMetrics, observation: WindowMetrics) -> StatisticalResult:
    """Compare one page's own baseline CTR against its observation-window
    CTR. Lower confidence by nature than a controlled-group comparison —
    it cannot distinguish the change's own effect from a site-wide or
    seasonal trend; see ``evaluate_controlled_group`` for that."""
    if baseline.impressions < MIN_IMPRESSIONS_PER_WINDOW or observation.impressions < MIN_IMPRESSIONS_PER_WINDOW:
        return StatisticalResult(
            decision=DECISION_INSUFFICIENT_EVIDENCE,
            notes=[f"Both windows need at least {MIN_IMPRESSIONS_PER_WINDOW} impressions."],
        )

    p1, p2 = baseline.ctr or 0.0, observation.ctr or 0.0
    effect_size = p2 - p1
    se = _two_proportion_se(p1, baseline.impressions, p2, observation.impressions)
    z = (effect_size / se) if se > 0 else 0.0
    decision = DECISION_NO_MEANINGFUL_DIFFERENCE if se == 0 else _decide_from_effect(effect_size, z)
    return StatisticalResult(
        decision=decision, effect_size=effect_size, z_score=z, p_value=_two_tailed_p(z) if se > 0 else 1.0,
        confidence=_confidence_for(baseline.impressions, observation.impressions),
        notes=["observational: no control group, lower-confidence by nature"],
    )


def evaluate_controlled_group(
    treatment_baseline: WindowMetrics, treatment_observation: WindowMetrics,
    control_baseline: WindowMetrics, control_observation: WindowMetrics,
) -> StatisticalResult:
    """Difference-in-differences: the treatment group's own CTR delta minus
    the control group's CTR delta, which cancels out a trend the two groups
    share (seasonality, a site-wide ranking shift) and would otherwise be
    misread as the change's own effect — see the "seasonal interference"
    test scenario."""
    windows = (treatment_baseline, treatment_observation, control_baseline, control_observation)
    if any(w.impressions < MIN_IMPRESSIONS_PER_WINDOW for w in windows):
        return StatisticalResult(
            decision=DECISION_INSUFFICIENT_EVIDENCE,
            notes=[f"Every window (treatment and control, baseline and observation) needs at least {MIN_IMPRESSIONS_PER_WINDOW} impressions."],
        )

    t1, t2 = treatment_baseline.ctr or 0.0, treatment_observation.ctr or 0.0
    c1, c2 = control_baseline.ctr or 0.0, control_observation.ctr or 0.0
    treatment_delta = t2 - t1
    control_delta = c2 - c1
    net_effect = treatment_delta - control_delta

    se_treatment = _two_proportion_se(t1, treatment_baseline.impressions, t2, treatment_observation.impressions)
    se_control = _two_proportion_se(c1, control_baseline.impressions, c2, control_observation.impressions)
    combined_se = math.sqrt(se_treatment**2 + se_control**2)
    z = (net_effect / combined_se) if combined_se > 0 else 0.0
    decision = DECISION_NO_MEANINGFUL_DIFFERENCE if combined_se == 0 else _decide_from_effect(net_effect, z)
    return StatisticalResult(
        decision=decision, effect_size=net_effect, z_score=z, p_value=_two_tailed_p(z) if combined_se > 0 else 1.0,
        confidence=_confidence_for(*[w.impressions for w in windows]),
        notes=[f"treatment delta {treatment_delta:+.4f}, control delta {control_delta:+.4f}, net {net_effect:+.4f}"],
    )
