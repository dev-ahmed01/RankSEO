"""Phase 4 — the adaptive SEO metadata engine.

Deterministic throughout: candidate generation, validation and scoring are
all plain Python over stored evidence. No LLM, no paid API is required for
any of it to function (see ``generator.py``'s optional AI provider hook,
which nothing in this package calls by default).

Pipeline: :mod:`profile` builds a page's evidence snapshot from Phase 2/3
data -> :mod:`generator` proposes 3-5 candidate titles/descriptions ->
:mod:`validation` + :mod:`scoring` grade each candidate, with hard failures
overriding the score -> :mod:`recommendations` turns an accepted Phase 3
opportunity plus its best-scoring candidate into a reviewable
recommendation and owns its Detected -> ... -> Retained/Rollback lifecycle.
"""
