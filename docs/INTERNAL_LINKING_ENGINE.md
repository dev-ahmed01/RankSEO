# Internal Linking Engine (Phase 8.5/8.6)

Implemented as part of the same Phase 8 module as content gaps and
decay — see `docs/CONTENT_INTELLIGENCE.md`'s "8.5/8.6 — Internal linking"
section for the full design, the three hard refusals (broken destination,
excluded destination, already-linked pair), and the test list. This file
exists as a separate pointer only because CLAUDE.md's Batch 3 deliverable
list names it specifically.

Code: `apps/api/rankseo/content/linking.py` and the shared helpers in
`apps/api/rankseo/content/graph.py`. API: `/sites/{id}/content/linking*`.
Dashboard: `apps/web/src/app/linking/page.tsx`.

**One-line summary of the one thing to know if you only read this file**:
recommendations are suggestion-only and will stay that way until a typed,
fingerprint-checked, rollback-capable content-block publisher exists on
top of Phase 5's manifest protocol — see the "not implemented" note at
the end of `docs/CONTENT_INTELLIGENCE.md`.
