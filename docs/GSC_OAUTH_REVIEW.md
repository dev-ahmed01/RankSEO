# Google Search Console OAuth — Batch 2.1 review

Item 7 of the Batch 2.1 hardening brief asked for a full review of the
live OAuth integration: token handling, property permissions, OAuth
state, refresh behaviour, credential encryption, reconnect/disconnect,
and exact Google Cloud Console configuration — with an explicit
instruction not to mark live validation as verified without actually
having tested it live. This document records that review's findings. No
code changed as a result of this review: the implementation (built in
Batch 1) was already correct against every point checked, and that
assessment is backed by the specific tests named below, not by inspection
alone.

## What was reviewed

Source: `apps/api/rankseo/gsc/oauth.py` (292 lines) and
`apps/api/rankseo/gsc/client.py` (property listing, permission filtering,
Search Analytics pagination). Tests: `apps/api/tests/test_google_contract.py`
(32 tests, all passing, against a mocked HTTP transport — see
"What remains genuinely unverified" below for why "mocked" is the honest
ceiling here).

| Area | Mechanism | Covering test(s) |
|---|---|---|
| OAuth state | Random 256-bit value, hashed at rest (`hash_token`), bound to both the authenticated user **and** their session id, single-use (`consumed_at`), expires in 10 minutes | `test_state_is_single_use`, `test_state_is_bound_to_the_user_and_session`, `test_unknown_state_is_refused`, `test_expired_state_is_refused` |
| PKCE | S256 challenge/verifier generated and checked on every authorize/exchange round-trip; always used, never optional | `test_authorize_url_contract`, `test_code_exchange_contract` |
| Scope verification | Only `webmasters.readonly` is requested; the scope **actually granted** in the token response is checked, not assumed, before a connection is ever marked connected | `test_exchange_refuses_a_grant_missing_the_required_scope` |
| Token handling | Access token cached with a 60-second-early expiry margin; refreshed transparently when stale; never returned to the browser — only connection status is | `test_cached_access_token_is_reused_until_expiry`, `test_expired_access_token_is_refreshed` |
| Credential encryption | Both access and refresh tokens are Fernet-encrypted (`RANKSEO_TOKEN_ENCRYPTION_KEY`) before every write; plaintext never touches the database | `test_refresh_token_is_encrypted_at_rest` |
| Refresh behaviour | A revoked grant (`invalid_grant`/`unauthorized_client`) marks the connection `revoked`, not a generic error, so the UI can tell "reconnect needed" apart from "transient failure" | `test_invalid_grant_is_surfaced_as_reconnect_required`, `test_revoked_grant_marks_the_connection_revoked` |
| Reconnect | A connection with no stored refresh token (never connected, or cleared by a disconnect) raises a clear `reconnect_required` error rather than failing obscurely | `test_missing_refresh_token_requires_reconnect` |
| Disconnect | Revokes the token at Google (best-effort) and clears both encrypted token columns locally — a disconnected connection cannot be resumed without a fresh OAuth grant | `test_disconnect_clears_the_stored_tokens` |
| Property permissions | `GET sites.list` results are filtered to `siteOwner`/`siteFullUser`/`siteRestrictedUser` before being offered as selectable properties (`client.py::has_read_permission`); a property the connected account does not actually have access to can never be selected | `test_sites_list_contract`; permission filtering reviewed directly in `rankseo/api/integrations.py` lines 185/217/241 |
| No token leakage | Error messages from Google's token endpoint are sanitised (`_safe_error`) before ever being logged or stored — a token value can never appear in a log line or an audit row | `test_token_errors_never_echo_the_token` |
| Honesty about live status | A connection row starts `pending`; nothing marks it `connected` except an actual successful grant | `test_live_oauth_is_not_claimed` |

Search Analytics ingestion (separate from OAuth itself, same package):
row-limit capping at the documented 25,000 maximum, bounded/flagged
pagination, quota-exhaustion and transient-error retry with backoff,
Pacific-day date semantics, and the final-data watermark are all
separately tested (`test_row_limit_is_capped_at_the_documented_maximum`
through `test_final_data_lags_behind_today`) and were not touched by this
review — they were already correct and already covered.

## What remains genuinely unverified

**No live Google Cloud OAuth client has been configured or exercised in
this environment, in this session or any prior one.** Every test above
runs against `httpx.MockTransport` — a faithful contract test (same
request shapes, same response parsing, same error classification Google's
real endpoints would produce) but not a live call. This is stated
explicitly and left as an open item in `docs/BUILD_STATUS.md`; it is not
re-labelled "verified" by this review, consistent with the brief's
explicit instruction.

## Google Cloud Console configuration (unchanged from Batch 1, re-verified here)

Documented in full in the README's "Setting up Google Search Console"
section:

1. Enable the **Search Console API** in Google Cloud Console.
2. Create an OAuth 2.0 client of type **Web application**.
3. Add the exact redirect URI the Integrations screen displays
   (`{origin}/api/v1/integrations/google/callback`).
4. Set four environment variables: `RANKSEO_GOOGLE_CLIENT_ID`,
   `RANKSEO_GOOGLE_CLIENT_SECRET`, `RANKSEO_GOOGLE_REDIRECT_URI`,
   `RANKSEO_TOKEN_ENCRYPTION_KEY` (a generated Fernet key).
5. Restart the API; the Integrations screen then offers "Connect Google".

This review confirms the steps are accurate against the actual code path
(`oauth.py::build_authorize_url` reads exactly those four settings) —
no change was needed.

## Conclusion

The implementation and its test coverage are correct and complete for
everything that can be verified without a real Google account. The one
honest gap — live end-to-end validation — requires a real Google Cloud
project and a real user consenting to a real OAuth grant, neither of which
this environment has. That gap is recorded, not hidden, in
`docs/BUILD_STATUS.md` and `docs/HANDOFF.md`.
