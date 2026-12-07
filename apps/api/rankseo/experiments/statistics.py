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

#: If the treatment and control groups' *baseline* (pre-treatment) CTRs
#: already differ by this much before anything happened, the groups were
#: not comparable to begin with and the difference-in-differences
#: assumption (both groups would have moved together absent the change)
#: cannot be trusted — see assess_pretreatment_balance.
MAX_PRETREATMENT_IMBALANCE_CTR = 0.01

#: A controlled-group comparison pooled across fewer than this many
#: distinct control pages cannot estimate between-page (cluster-level)
#: variance at all, only within-page binomial noise — see
#: evaluate_controlled_group's docstring on why that understates true
#: uncertainty whenever pages differ in their own baseline behaviour.
MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE = 2


@dataclass(slots=True)
class StatisticalResult:
    decision: str
    effect_size: float | None = None
    z_score: float | None = None
    p_value: float | None = None
    confidence: str = "insufficient_evidence"
    notes: list[str] = field(default_factory=list)
    causal_claim: str = "none"


def assess_pretreatment_balance(treatment_baseline: WindowMetrics, control_baseline: WindowMetrics) -> tuple[bool, str]:
    """Senior-review addition: a controlled-group comparison is only valid
    if the treatment and control groups were actually comparable *before*
    the change — the whole point of a control group is that it would have
    moved the same way the treatment page did if nothing had happened, and
    that assumption is unsupported if their baseline CTRs already differed
    materially. Returns ``(balanced, note)``; an unbalanced baseline is
    surfaced as a contamination flag by the engine, not silently ignored.
    """
    if treatment_baseline.impressions < MIN_IMPRESSIONS_PER_WINDOW or control_baseline.impressions < MIN_IMPRESSIONS_PER_WINDOW:
        return True, "Baseline balance not assessed: one side has too few impressions to tell."
    t1, c1 = treatment_baseline.ctr or 0.0, control_baseline.ctr or 0.0
    se = _two_proportion_se(t1, treatment_baseline.impressions, c1, control_baseline.impressions)
    diff = t1 - c1
    z = (diff / se) if se > 0 else 0.0
    statistically_different = se > 0 and abs(z) >= Z_CRITICAL
    materially_different = abs(diff) >= MAX_PRETREATMENT_IMBALANCE_CTR
    if statistically_different and materially_different:
        return False, (
            f"Treatment and control baselines differ by {diff:+.4f} CTR (z={z:.2f}) before the change — the groups "
            f"were not comparable to begin with, so a difference-in-differences read of this experiment cannot be trusted."
        )
    return True, f"Baseline balance acceptable (treatment {t1:.4f} vs control {c1:.4f})."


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
    it cannot distinguish the change's own effect from a site-wide trend,
    a ranking shift, a seasonal swing, or a change in which queries drove
    traffic, and this result is never evidence of causation, only of a
    correlation worth a human's attention. See ``evaluate_controlled_group``
    for the design that actually controls for a shared trend."""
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
        notes=[
            "observational: no control group, lower-confidence by nature",
            "cannot separate this page's own change from ranking shifts, seasonality, or a change in which queries drove its traffic",
        ],
        causal_claim="none — observational correlation only, never treated as proof of causation",
    )


def evaluate_controlled_group(
    treatment_baseline: WindowMetrics, treatment_observation: WindowMetrics,
    control_baseline: WindowMetrics, control_observation: WindowMetrics,
    *, control_page_deltas: list[float] | None = None,
) -> StatisticalResult:
    """Difference-in-differences: the treatment group's own CTR delta minus
    the control group's CTR delta, which cancels out a trend the two groups
    share (seasonality, a site-wide ranking shift) and would otherwise be
    misread as the change's own effect — see the "seasonal interference"
    test scenario.

    ``control_page_deltas``: the individual (observation CTR − baseline
    CTR) for each control page, when the control group has more than one.
    Pooling several pages' impressions into one combined proportion (the
    ``control_baseline``/``control_observation`` arguments) treats every
    impression as an independent trial from one shared distribution, which
    is wrong whenever pages differ in their own baseline behaviour — it
    collapses genuine *between-page* variance into the (much smaller)
    *within-page* binomial variance and understates the true uncertainty,
    a textbook pseudo-replication error. When at least
    ``MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE`` deltas are supplied, this
    function additionally computes the variance *across those deltas* and
    uses whichever estimate is larger — i.e. it never reports less
    uncertainty than the page-level spread alone would justify, even
    though the simpler pooled estimate is kept as a floor.
    """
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
    se_control_pooled = _two_proportion_se(c1, control_baseline.impressions, c2, control_observation.impressions)

    notes = [f"treatment delta {treatment_delta:+.4f}, control delta {control_delta:+.4f}, net {net_effect:+.4f}"]
    se_control = se_control_pooled
    if control_page_deltas is not None and len(control_page_deltas) >= MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE:
        n = len(control_page_deltas)
        mean_delta = sum(control_page_deltas) / n
        sample_variance = sum((d - mean_delta) ** 2 for d in control_page_deltas) / (n - 1)
        se_between_pages = math.sqrt(sample_variance / n)
        if se_between_pages > se_control_pooled:
            se_control = se_between_pages
            notes.append(
                f"control group spans {n} pages with uneven behaviour (between-page SE {se_between_pages:.4f} > "
                f"pooled-impression SE {se_control_pooled:.4f}); using the larger, more conservative estimate rather "
                f"than treating every control impression as independent."
            )
    elif control_page_deltas is not None and len(control_page_deltas) < MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE:
        notes.append(
            f"only {len(control_page_deltas)} control page(s): cannot estimate between-page variance, so this "
            f"result relies on the pooled-impression estimate alone and should be read as lower-confidence."
        )

    combined_se = math.sqrt(se_treatment**2 + se_control**2)
    z = (net_effect / combined_se) if combined_se > 0 else 0.0
    decision = DECISION_NO_MEANINGFUL_DIFFERENCE if combined_se == 0 else _decide_from_effect(net_effect, z)
    confidence = _confidence_for(*[w.impressions for w in windows])
    if control_page_deltas is not None and len(control_page_deltas) < MIN_CONTROL_PAGES_FOR_CLUSTER_VARIANCE and confidence == "high":
        confidence = "medium"  # a single control page cannot earn the top confidence tier regardless of volume
    return StatisticalResult(
        decision=decision, effect_size=net_effect, z_score=z, p_value=_two_tailed_p(z) if combined_se > 0 else 1.0,
        confidence=confidence, notes=notes,
        causal_claim="suggestive — a matched control nets out shared trends, but this is not a randomised experiment",
    )
