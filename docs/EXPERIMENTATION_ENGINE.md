# Experimentation engine (Phase 6)

Source of truth: `apps/api/rankseo/experiments/`. This document describes
what that code does, why, and exactly which engineering defaults it uses —
none of which are claims about what Google itself requires.

## What an experiment measures, and what it never claims

An experiment answers one question: *did this specific, already-published
metadata change move this page's own click-through rate, measured against
real Search Console data?* It never claims to prove a ranking improvement,
never claims a synthetic/deterministic test dataset demonstrates a
real-world outcome, and never promises an outcome for any future change.
All of this is enforced by what the engine is actually capable of
computing — a CTR delta with a stated confidence level — not by a separate
disclaimer bolted on afterward.

## Two modes

- **`single_page_observational`**: compares the page's own baseline-window
  CTR to its observation-window CTR. Cannot distinguish the metadata
  change's own effect from a site-wide or seasonal trend the whole site
  experienced at the same time — lower confidence by nature, and labelled
  as such everywhere it is surfaced.
- **`controlled_group`**: additionally compares a matched set of **control**
  pages (chosen by the operator, never changed during the window) across
  the same two windows, and nets the control group's own delta out of the
  treatment page's delta (a standard difference-in-differences design).
  This is what correctly tells apart a real effect from a shared trend —
  see the "seasonal interference" scenario below.

Both modes read the exact same `search_page_daily` grain, and the exact
same aggregation rule, Phase 3/4 already use: CTR = sum(clicks) /
sum(impressions); position is weighted by impressions. A window with zero
impressions yields `ctr=None`, never a fabricated `0.0`.

## The statistical decision engine

Pure Python, `math.erf` only — no SciPy/NumPy/statsmodels dependency. A
plain two-proportion z-test on CTR (`statistics.py`):

```
p1 = baseline_clicks / baseline_impressions
p2 = observation_clicks / observation_impressions
pooled = (baseline_clicks + observation_clicks) / (baseline_impressions + observation_impressions)
se = sqrt(pooled * (1 - pooled) * (1/baseline_impressions + 1/observation_impressions))
z = (p2 - p1) / se
```

For `controlled_group`, the same z-test is run independently on the
treatment pair and the control pair, and the two effect sizes are
subtracted (`net_effect = treatment_delta - control_delta`) with a combined
standard error (`sqrt(se_treatment² + se_control²)`).

Configurable, documented engineering defaults (`statistics.py`):

| Constant | Value | Why |
|---|---|---|
| `MIN_IMPRESSIONS_PER_WINDOW` | 100 | Below this, a CTR ratio is dominated by noise regardless of its nominal size. |
| `MIN_EFFECT_SIZE_CTR` | 0.005 (0.5 pp) | Guards against a statistically "significant" but practically meaningless wobble on a very large sample. |
| `Z_CRITICAL` | 1.96 | 95% two-tailed — the brief's own "meaningful difference" bar, not a Google standard. |

## Six decisions, and the eight named test scenarios

`DECISION_IMPROVED` / `DECISION_DECLINED` / `DECISION_NO_MEANINGFUL_DIFFERENCE`
/ `DECISION_INSUFFICIENT_EVIDENCE` / `DECISION_EXPERIMENT_COMPROMISED` /
`DECISION_CONTINUE_MONITORING`. All eight scenarios the build contract asks
for are implemented as deterministic unit tests in
`apps/api/tests/test_experimentation_engine.py::TestEightScenarios` plus
two further dedicated tests, and all currently pass:

1. **Genuine improvement** — baseline 50/5000 clicks/impressions,
   observation 150/5000 → `improved`.
2. **Decline** — the same numbers reversed → `declined`.
3. **No effect** — 100/5000 vs 103/5000 → `no_meaningful_difference`
   (the nominal CTR moved, but not enough to clear `MIN_EFFECT_SIZE_CTR`).
4. **Low sample** — 2/20 vs 5/20 → `insufficient_evidence` (below
   `MIN_IMPRESSIONS_PER_WINDOW`).
5. **Seasonal interference** — treatment and a matched control group both
   show the identical 50→150-click lift. `single_page_observational`
   alone reports `improved` (it has no way to know the lift was shared);
   `controlled_group` correctly reports `no_meaningful_difference` once the
   control group's own identical delta is netted out. This is, concretely,
   the reason the controlled mode exists.
6. **Ranking/position changes unrelated to the metadata** — the statistics
   module alone would say `improved` on the raw numbers; `contamination.py`
   independently flags a ≥3-position average swing during the observation
   window (`POSITION_SHIFT_CONTAMINATION_THRESHOLD`) and `engine.py`
   overrides the decision to `experiment_compromised` regardless of what
   the CTR numbers say.
7. **Incomplete/missing data** — a window with zero impressions on both
   sides → `insufficient_evidence`; separately, an observation window that
   has not yet elapsed → `continue_monitoring` (the engine never evaluates
   early).
8. **Control group contamination** — one of the control pages itself
   receives a `MetadataVersion` publish during the observation window;
   `contamination.py` detects this via `MetadataVersion.deployed_at` and
   forces `experiment_compromised`, independent of every number.

## What happens after a decision (`actions.py`)

| Decision | Proposed action | Effect if applied |
|---|---|---|
| Improved | `retain` | The recommendation moves to `retained` (Phase 4's state machine). |
| Declined | `restore` | Phase 5's `rollback_page` runs — restore the previous version, or native metadata if there was none. |
| No meaningful difference | `retain` | No evidence of harm; nothing is undone. |
| Insufficient evidence / window not complete | `extend` | The observation window is pushed forward by another full cycle; nothing executes. |
| Experiment compromised | `investigate` | Flagged for a human; never auto-resolved. |

**Every action requires a human click by default.** Automatic application
reuses Phase 5's *exact* double opt-in
(`PublishingPolicy.mode == policy_based_automation` **and**
`ConnectorInstallation.publishing_enabled`) — `automation_is_authorised()`
in `actions.py` — so "automation" never means something different for
experiments than it means for publishing.

**Churn/loop guard**: after `CHURN_LIMIT` (3) consecutive non-improved
terminal outcomes on the same page, the engine proposes `pause` instead of
`restore`/`retain` again, however the latest numbers read, and says exactly
why (`decide_action()`'s reason string). A page that keeps failing to
improve is handed to a human, never retried forever.

## The continuous learning knowledge base

`learning.py` tallies, per site, per **strategy** (the Phase 4 generation
strategy that produced the tested candidate) and per **page category**: how
many times that dimension's experiments were improved / declined / no
effect / compromised, and a derived `preference_score =
(improved − declined) / total` (0.0, neutral, when there is no history).
Only `LEARNING_ELIGIBLE_DECISIONS` (improved, declined, no_meaningful_
difference, experiment_compromised) ever update it —
`insufficient_evidence` and `continue_monitoring` teach nothing, by design.
Every record is keyed by `site_id`; nothing in this module ever reads
another site's rows — see `docs/LEARNING_ENGINE.md`.

## Scheduling

Consistent with Batch 1's documented decision not to run an in-process
Celery/Redis-style beat scheduler (`docs/architecture.md`), the cadences in
`scheduling.py` (`DAILY_SYNC_INTERVAL_DAYS=1`,
`WEEKLY_GENERATION_INTERVAL_DAYS=7`, `DEFAULT_OBSERVATION_DAYS=28`,
`MIN_CHANGE_INTERVAL_DAYS=28`) are documented engineering defaults driven by
a host-level cron, not an in-process timer. Recommended crontab lines for a
VPS deployment:

```cron
# Evaluate every due experiment once a day.
0 3 * * * cd /opt/rankseo/apps/api && python -m rankseo.cli sweep-experiments

# (Phase 2/3's own daily sync/detection and Phase 4's weekly generation
# follow the identical pattern via their own existing CLI/job triggers.)
```

`python -m rankseo.cli sweep-experiments` enqueues (and, unless
`--no-drain`, immediately runs) an `experiment_sweep` job per site that has
at least one `measuring` experiment. The job itself
(`rankseo/tasks.py::experiment_sweep`) is bounded, cancellable, and never
aborts the whole batch if one experiment's evaluation fails.

## Tests

26 tests in `test_experimentation_engine.py`: the 8 named scenarios, the
position-shift and control-contamination overrides, window-completeness
and window-extension behaviour, the full improved→retain and
declined→restore lifecycles (including the auto-apply-authorised and
not-authorised branches), the compromised-never-feeds-learning-as-evidence
guarantee, per-site learning isolation, the churn guard, and the API/tenancy
surface (role checks, cross-tenant 404s, a full create→evaluate→list
journey through the real HTTP API). All passing alongside the full existing
603-test backend suite, 0 migration drift, ruff clean.

## Known limitations

- Scheduling cadence is cron-driven by design (see above); there is no
  in-process scheduler to test against a simulated clock, so the cadence
  itself is documented rather than integration-tested.
- `controlled_group` combines every control page into one pooled aggregate
  rather than running a per-page test and combining results — a reasonable,
  standard simplification, but not the only valid design.
