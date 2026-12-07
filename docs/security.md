# Security

This document describes what RankSEO actually does and why, with pointers to
the code that enforces it and the tests that verify it. It does not describe
aspirational controls.

## Threat model for this batch

RankSEO in Batch 1 reads data about websites (crawls pages, imports Search
Console data) and never writes to them. The two assets that matter most are:
(1) tenant isolation — one customer's data must never be reachable by
another — and (2) the crawler's outbound network access, which runs against
URLs the operator does not fully control and must not become a vector to
reach internal infrastructure.

## 1. Authentication

- **Passwords**: Argon2id (`argon2-cffi`), parameters `time_cost=2,
  memory_cost=19456, parallelism=1` — the OWASP-recommended baseline
  (`rankseo/security.py`). A password policy requires 12+ characters across
  three of {lower, upper, digit, symbol}, enforced both client- and
  server-side. Hashes are rehashed transparently on login if parameters are
  upgraded (`needs_rehash`).
- **No default account.** `POST /auth/register-owner` creates exactly one
  owner, once; `GET /auth/bootstrap-state` tells the UI whether this is still
  possible. There is no seeded admin password anywhere in the codebase —
  verified by `test_no_shared_default_admin_password_exists`, which attempts
  login with a list of common default credentials against a fresh database
  and asserts every one fails.
- **Sessions are server-side.** A session token is a random 256-bit value;
  only its HMAC (keyed with the server secret) is stored
  (`UserSession.token_hash`). The raw token lives only in an `HttpOnly`,
  `SameSite=Lax` cookie — never in a JS-readable variable, never in
  `localStorage`. Sessions expire (`session_ttl_hours`, default 12h) and are
  separately idle-timed out (`session_idle_timeout_minutes`, default 240m).
- **Login rate limiting**: failed attempts are tracked per
  `hash(ip) + email` key; 8 failures in a 5-minute window trigger a 429 for 15
  minutes. The limiter runs an Argon2 verify against a dummy hash even when the
  email is unknown, so the response timing does not reveal whether an account
  exists.
- **Password change revokes every session for that user**, including the one
  making the request — forcing a fresh, deliberate sign-in.

## 2. CSRF

Double-submit pattern: `GET /auth/session` returns a fresh CSRF token (also
set in a **non**-`HttpOnly` cookie so the SPA can read it), which must be
echoed in an `X-CSRF-Token` header on every state-changing request
(`POST`/`PATCH`/`PUT`/`DELETE`). The header is compared against the session's
stored hash with `hmac.compare_digest`. Verified in
`test_state_changing_request_without_csrf_header_is_refused` and the
wrong-token variant.

## 3. Multi-tenancy and cross-tenant isolation

Every tenant-owned table carries `workspace_id`. Tables that hang off a site
additionally use a **composite foreign key** `(site_id, workspace_id) →
sites(id, workspace_id)` (see `models.py`), which makes it structurally
impossible for a row to reference a site in a different tenant, not merely
application-logic-impossible.

**Resolution, not filtering.** Every per-resource endpoint resolves its
target by joining through the caller's own membership in the query itself
(`deps.py::resolve_site`, `resolve_workspace`) — it never loads a resource by
raw ID and then checks ownership afterward. The consequence: a request for
another tenant's resource returns **404, never 403**. A 403 would confirm the
ID exists; 404 reveals nothing. This is checked for 16 read endpoints and 6
write endpoints in `test_auth_and_tenancy.py`
(`test_cross_tenant_site_reads_return_404_not_403`,
`test_cross_tenant_site_writes_are_refused`, and the workspace/job/membership
equivalents), and separately that a simply-nonexistent ID gets the identical
404 — so the response gives an attacker no signal either way.

**Roles**: `viewer` (read-only), `editor` (manages authorised site data:
crawls, imports, business profile, opportunity review), `owner` (additionally:
memberships, credentials, authorisation confirmation, data deletion). Enforced
server-side per-route via `role_guard`/`workspace_role_guard` dependencies,
never only hidden in the UI. A workspace cannot be left without an owner
(`test_workspace_must_keep_an_owner`). Removing a member revokes their active
sessions immediately.

## 4. Crawler and SSRF protection (`rankseo/crawl/netguard.py`)

This is the highest-risk surface in the system: the crawler fetches
attacker-influenced URLs (a customer-registered site, its sitemap, its
internal links). `safe_fetch` is the single choke point all of it goes
through — the crawler and the ownership-verification check both call it, with
**no relaxed mode for either**.

Guarantees, each with a dedicated test in `test_netguard.py`:

- Only `http`/`https`; plain HTTP rejected unless explicitly allowed (and only
  ever allowed for the `*.rankseo.test` fixture origins, never for a live
  site).
- No credentials in the URL (`user:pass@host` rejected).
- **DNS is resolved once per hop, and every returned address is validated** —
  not just the first one. A hostname resolving to a mix of one public and one
  private address fails closed
  (`test_rebinding_hostname_resolving_to_mixed_addresses_is_rejected`).
- Private, loopback, link-local, multicast, reserved, CGNAT (100.64/10),
  IPv4-mapped IPv6, 6to4 and Teredo-tunnelled addresses are all blocked, plus
  the well-known cloud metadata IP/hostnames (169.254.169.254,
  `metadata.google.internal`, etc.) by both address and hostname.
- **The socket is pinned to the validated IP** (`request_url` is built with
  the literal IP, not the hostname) while the `Host` header and TLS SNI keep
  the original hostname — this closes the TOCTOU/DNS-rebinding window between
  "we checked this IP" and "we connected to this IP", verified in
  `test_socket_is_pinned_to_the_validated_address`.
- Redirects are followed manually, one hop at a time, and **each hop is
  re-validated from scratch** — a redirect to an internal address is caught
  even if the initial URL was fine
  (`test_redirect_to_private_address_is_blocked`). Redirect count is bounded
  (default 5).
- Response size is bounded during streaming, not just by a trusted
  `Content-Length` header (`test_undeclared_oversized_body_is_truncated`).
- An identifiable `User-Agent` is always sent (`RankSEOBot/0.1 (+url)`).

**robots.txt** honours longest-match per Google's own semantics and **fails
closed** on a persistent 5xx (treated as disallow-all, matching how Google
itself behaves) rather than crawling an uncertain site.

**Sitemap XML** is parsed with `defusedxml`, forbidding DTDs, external
entities and entity expansion — both XXE and the "billion laughs" attack are
refused outright (`test_xxe_is_refused`, `test_entity_expansion_is_refused`),
not merely rate-limited.

**Verification requests use the identical path.** There is no separate,
weaker "just check this one file" fetcher — `services/verification.py` calls
`safe_fetch` directly.

## 5. OAuth and token storage

- Google OAuth uses **PKCE (S256)** always, requests only the **read-only**
  `webmasters.readonly` scope, and **verifies the scope actually granted**
  before marking a connection "connected" — a grant missing the scope is
  rejected (`test_exchange_refuses_a_grant_missing_the_required_scope`).
- OAuth `state` is a random token whose **hash** is stored, bound to the
  authenticated user id **and** session id, expires in 10 minutes, and is
  **single-use** — replaying a consumed state fails
  (`test_state_is_single_use`). State belonging to a different user or
  session is rejected even if otherwise valid
  (`test_state_is_bound_to_the_user_and_session`).
- Refresh tokens are **encrypted at rest** with Fernet
  (`RANKSEO_TOKEN_ENCRYPTION_KEY`); the plaintext token is never stored and
  never returned to the browser — the API only ever reports connection
  *status*. Verified by `test_refresh_token_is_encrypted_at_rest`, which
  asserts the raw token string does not appear anywhere in the stored row.
- A Google error response is parsed only for its `status`/`message` fields
  before being surfaced — never the raw body — so a token accidentally
  embedded in an error response from Google cannot leak into RankSEO's own
  error messages or logs (`test_token_errors_never_echo_the_token`).

## 6. Audit logging

Every state change is written to an append-only `audit_events` table with the
actor, the action, and (where relevant) the previous and new values. A
scrubbing pass (`audit.py::_scrub`) removes any key matching a credential-shaped
name (`password`, `token`, `secret`, `client_secret`, `authorization`,
`cookie`, …) recursively through nested structures before the row is written —
not applied at read time, applied before the write, so there is no window
where a credential sits in the database even briefly.
`test_audit_entries_never_contain_credentials` greps the full audit response
body for Argon2 hash prefixes, token prefixes and secret markers.

## 7. Production configuration fails closed

`Settings` (`rankseo/config.py`) validates itself at startup when
`RANKSEO_ENV=production` and refuses to boot — collecting and reporting
**every** problem at once, not just the first — if:

- the secret key is a known placeholder or under 32 characters,
- no token encryption key is set,
- the database is SQLite rather than PostgreSQL,
- cookies are not marked `Secure`,
- `TRUSTED_HOSTS` is still the wildcard `*`,
- any allowed CORS origin is plain `http://`,
- private-host crawling is left enabled.

Eight scenarios are each individually tested in
`test_insecure_production_config_fails_closed`; `development` and `test`
environments tolerate the same defaults so local setup stays simple.

## 8. HTTP response hardening

Every response carries `X-Content-Type-Options: nosniff`,
`X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`,
`Cross-Origin-Opener-Policy: same-origin`, a restrictive `Permissions-Policy`,
and — in production — `Strict-Transport-Security`. CORS is restricted to the
configured origin list; the API docs UI (`/api/docs`) is disabled entirely in
production.

## 10. Batch 2 (Phases 4-6)

Everything above (tenancy, RBAC, CSRF, session handling, HTTP hardening)
applies unchanged to every Phase 4-6 route — they resolve tenancy through
the identical `SiteDep`/`SiteEditorDep`/`SiteOwnerDep` pattern. Batch 2's
one genuinely new asset class is Phase 5's connector: a scoped bearer
credential and an Ed25519 signing key that, if compromised, could affect
what a real customer's visitors and Google see. That threat model — manifest
tampering, replay, cross-tenant credential access, signing-key compromise,
rate limiting, rollback integrity, and the publish-time concurrency
limitation that is **not** fully closed in this batch — is documented in
full in `docs/PUBLISHING_SECURITY.md`, with each control's covering test
named explicitly. Nothing in Phases 4 or 6 introduces a new write path to
anything external; Phase 4 only ever stores proposed text, and Phase 6 only
ever reads Search Console data and proposes (or, if explicitly authorised,
applies) a Phase 4/5 action.

## 11. Known limitations (honest gaps)

- **DNS TXT verification** requires the optional `dnspython` package, which is
  not installed by default; without it the API returns a clear
  "install dnspython or use the .well-known method" message rather than
  silently failing. It has not been exercised against a real DNS provider.
- **Google OAuth has never been exercised live** — only the mocked HTTP
  contract has been tested (32 tests in `test_google_contract.py`). The code
  path is complete but an actual Google Cloud OAuth client has not been
  configured and tested end to end in this environment. See
  `docs/BUILD_STATUS.md`.
- **No automated dependency vulnerability scanning** is configured yet (no
  `pip-audit`/`npm audit` CI step). `requirements.lock` pins exact versions,
  which at least makes a future audit reproducible.
- **Rate limiting covers only login.** There is no general per-IP or
  per-account API rate limit on other endpoints yet; a VPS deployment should
  put a reverse proxy (nginx/Caddy) in front with its own rate limiting until
  that is added.
- **Secrets in environment variables**, not a dedicated secrets manager — the
  standard approach for a single-VPS deployment, but worth revisiting if
  RankSEO moves to a managed platform with a secrets store.
