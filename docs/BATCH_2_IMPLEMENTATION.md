# Batch 2 implementation overview

Phases 4-6 of RankSEO, built on top of the completed Batch 1 foundation
(Phases 1-3, branch `feat/batch-1-phases-1-3`, PR #1). This document is the
entry point; it links out to the detailed design doc for each phase rather
than repeating them.

## Branch and commits

Branch `feat/batch-2-phases-4-6`, branched from `feat/batch-1-phases-1-3`
(not `main`, which still only has the original `CLAUDE.md` — Batch 1 exists
as real commits on its own branch, not yet merged). Three commits, one per
phase, each gated on its own full test run before being made:

| Commit | Phase | What it adds |
|---|---|---|
| `5b7ad69` | 4 | Adaptive SEO metadata engine |
| `da19377` | 5 | Embedded website optimisation connector |
| `5300c3c` | 6 | SEO experimentation and continuous learning |

## What was built, phase by phase

- **Phase 4 — Adaptive metadata engine**: ten deterministic candidate
  generation strategies, a 7-component weighted quality score, hard
  validation rules that override the score outright, and the full
  Detected → … → Retained/Rollback approval lifecycle, enforced
  server-side. No AI API, anywhere. Full detail: `docs/METADATA_ENGINE.md`.
- **Phase 5 — Publishing connector**: a pull-model connector (RankSEO never
  writes to a customer's server) built around Ed25519-signed, versioned,
  replay-protected manifests; a real, independently-tested TypeScript SDK
  (`packages/connector-sdk`); a three-mode deployment policy engine with
  Monitor Only as the hard default. Full detail:
  `docs/CONNECTOR_SDK.md`, `docs/PUBLISHING_SECURITY.md`.
- **Phase 6 — Experimentation and continuous learning**: a two-proportion
  z-test statistical decision engine (observational and controlled-group
  modes), contamination detection, a per-site learning knowledge base, and
  adaptive actions gated by the same automation opt-in Phase 5 uses. Full
  detail: `docs/EXPERIMENTATION_ENGINE.md`, `docs/LEARNING_ENGINE.md`.

## Data model

16 new tables across the three phases (6 + 7 + 4 — see each phase's own
migration), every one tenant-scoped (`workspace_id`), composite-FK'd where
a downstream table references it, with a scoped-uniqueness/indexing pattern
identical to Batch 1's. Three Alembic migrations
(`b9837c5c585e`, `fb462114b224`, `3951dadb17f5`), each verified against a
clean database to apply with **zero drift** on a subsequent autogenerate
check — reconfirmed again after all three phases were complete.

## API surface added

- `/sites/{id}/pages/{id}/profile`, `/sites/{id}/optimisation/*` (Phase 4)
- `/sites/{id}/connector/*`, `/sites/{id}/publishing/*`, `/connector/*`
  (connector-facing, no `site_id` parameter — Phase 5)
- `/sites/{id}/experiments/*`, `/sites/{id}/learning` (Phase 6)

Every admin route resolves tenancy through the identical
`SiteDep`/`SiteEditorDep`/`SiteOwnerDep` dependency pattern Batch 1
established; every connector-facing route resolves its site exclusively
from the authenticating credential.

## Tests

| Suite | Count |
|---|---|
| Batch 1 (inherited, re-verified) | 491 |
| Phase 4 (`test_metadata_engine.py`, `test_optimisation_engine.py`) | 53 |
| Phase 5 (`test_publishing_connector.py`) | 33 |
| Phase 6 (`test_experimentation_engine.py`) | 26 |
| End-to-end acceptance journey (`test_end_to_end_lifecycle.py`) | 16 |
| **Backend total** | **619**, all passing |
| Connector SDK (`packages/connector-sdk`, vitest) | 16, all passing |
| Web frontend (`apps/web`, vitest) | 22, all passing |

Plus: ruff clean, `npx tsc --noEmit` clean (web + SDK), 0 npm audit
vulnerabilities, zero Alembic migration drift, `next build` succeeds for
all 15 routes.

## The end-to-end acceptance journey

`apps/api/tests/test_end_to_end_lifecycle.py` runs the full chain the
build contract's final gate asks for, against the real UK
student-accommodation demo fixture that excludes London:

```
Detection -> Generation -> Validation -> Approval -> Deployment ->
Verification -> Experiment -> Evaluation -> Learning -> Retain/Rollback
```

with the headline check re-proven at the full-system level (not just
inside Phase 4): every candidate generated across this entire run is free
of the word "london", confirmed by scanning every `MetadataCandidate` row
the run produced — including ones generated from the single
highest-scored opportunity on the site. The same test file also exercises
a second page through a genuinely declined experiment, proving the
restore/rollback path, and the connector security checks (invalid
signature, revoked credential, cross-tenant isolation) against the exact
connector this run installs.

## Performance at Batch 2's required scale

See `docs/PERFORMANCE_BENCHMARKS.md` (updated) for the full Phase 4-6
numbers — `apps/api/scripts/benchmark_batch2.py`, run against real
hardware, achieving the build contract's 5,000-candidate /
1,000-version / 100-experiment targets (or documenting exactly how close
the run came and why, with no number asserted that was not actually
measured).

## Security review

See `docs/PUBLISHING_SECURITY.md` for the Phase 5-specific connector threat
model (manifest tampering, replay, cross-tenant credential access,
signing-key compromise, rate limiting, rollback integrity) and
`docs/security.md` (Batch 1) for the platform-wide model Phases 4-6 inherit
unchanged (tenancy, RBAC, CSRF, session handling).

## What was deliberately not built in Batch 2

- The Phase 4 generator does not yet consult Phase 6's learning
  `preference_score` — the accessor exists and is tested; wiring it in was
  judged not worth the regression risk to already-tested, committed Phase
  4 logic under this batch's time budget. See `docs/LEARNING_ENGINE.md`.
- WordPress/Shopify connector adapters — the manifest protocol itself is
  adapter-agnostic; only the Next.js/Node SSR example is wired up this
  batch, per the build contract's own "extensible adapters for future..."
  wording.
- A distributed rate limiter or row-level publish lock (documented, not
  silently assumed away, in `docs/PUBLISHING_SECURITY.md`'s known
  limitation).
- An in-process beat scheduler — Phase 6's cadences are cron-driven by
  design, consistent with Batch 1's own documented architecture decision.
- No live Google OAuth/GSC credentials were available in this environment;
  Phase 2's existing mocked-HTTP-contract test coverage from Batch 1 is
  unchanged by Batch 2 and this remains a recorded live-validation gap, not
  a Batch 2 regression.

## Next steps (Batch 3)

Per `CLAUDE.md`: Phases 7-9 — technical SEO fixes, content/internal links,
competitor/geographic/AI search intelligence. The two "deliberately not
built" items above (learning-engine wiring into generation, a publish-time
row lock) are natural small prerequisites worth picking up early in that
batch, before the larger new phases. See `docs/HANDOFF.md` for the
complete next-agent brief.
