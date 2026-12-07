"""Phase 5 — the embedded website optimisation connector.

This package is RankSEO's only code that touches a customer's deployed
metadata, and it is strictly a *pull* model: the connector fetches a signed
manifest from RankSEO; nothing here ever pushes code, markup or a request
that changes the customer's server. See docs/PUBLISHING_SECURITY.md.

:mod:`signing` — Ed25519 keypairs and manifest signatures, via the stdlib
``cryptography`` package already used for Fernet (no new dependency).
:mod:`manifests` — canonical manifest construction and the monotonic
per-site version counter.
:mod:`policy` — the three operational modes (monitor-only, approval-required,
policy-based-automation) and every configurable guard.
:mod:`deployment` — orchestrates recommendation -> manifest -> publish,
calling :func:`rankseo.optimisation.recommendations.revalidate_before_publish`
first, exactly as the build contract requires.
:mod:`verification` — post-publish checks using the existing SSRF-hardened
:func:`rankseo.crawl.netguard.safe_fetch`, never a separate fetch path.
"""
