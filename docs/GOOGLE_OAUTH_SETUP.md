# Google Search Console: setup and onboarding guide

This expands README's "Setting up Google Search Console" quick version
into the full walkthrough, and is explicit throughout about **what has
actually been verified versus what requires a real Google account to
verify** — see §6.

Optional for RankSEO as a whole: the CSV import path (Phase 2.5) works
completely without any of this. Do this only when live, automatically-
refreshing Search Console data is wanted instead of manual CSV exports.

## 1. Create or choose a Google Cloud project

1. Go to the [Google Cloud Console](https://console.cloud.google.com/).
2. Create a new project (or use an existing one dedicated to this
   integration — a dedicated project makes scope/credential rotation
   simpler later).

## 2. Enable the Search Console API

1. In the project, go to **APIs & Services → Library**.
2. Search for **"Search Console API"** and enable it.
3. Confirm it's enabled under **APIs & Services → Enabled APIs & services**.

RankSEO requests only the read-only webmasters scope
(`https://www.googleapis.com/auth/webmasters.readonly`) — it never
requests write access to Search Console, and the code path enforces this
(`gsc/oauth.py`'s `build_authorize_url`).

## 3. Configure the OAuth consent screen

1. **APIs & Services → OAuth consent screen**.
2. User type: **External** (unless every RankSEO user is inside one
   Google Workspace organisation, in which case **Internal** is simpler
   and skips the verification/test-user steps below entirely).
3. Fill in the app name, support email, and developer contact email.
4. **Scopes**: add `.../auth/webmasters.readonly` explicitly — don't
   rely on a broader scope being implicitly sufficient.
5. **Test users** (External + not yet verified by Google): add every
   Google account that will connect a real Search Console property
   during development/staging. An unverified External app can only
   complete the OAuth flow for accounts explicitly listed here.
6. Google's own verification review (needed before *any* Google account
   can connect, not just listed test users) is a separate, Google-side
   process with its own timeline — budget for this separately from
   RankSEO's own deployment; it is not something this codebase can
   speed up or bypass.

## 4. Create OAuth client credentials

1. **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
2. Application type: **Web application**.
3. **Authorized redirect URIs**: add exactly
   `https://your-domain.com/api/v1/integrations/google/callback`
   (or `http://localhost:8000/api/v1/integrations/google/callback` for
   local development) — must match the `RANKSEO_GOOGLE_REDIRECT_URI`
   environment variable **exactly**, including scheme and trailing
   path; the RankSEO dashboard's Integrations screen also displays the
   exact URI it expects, so copy from there rather than retyping it.
4. Save the generated **Client ID** and **Client Secret** — the secret
   is shown once; store it immediately in your password manager, not
   just in `.env`.

## 5. Configure RankSEO

Four environment variables (`apps/api/.env` in production, or your local
`.env` in development):

```bash
RANKSEO_GOOGLE_CLIENT_ID=<from step 4>
RANKSEO_GOOGLE_CLIENT_SECRET=<from step 4>
RANKSEO_GOOGLE_REDIRECT_URI=https://your-domain.com/api/v1/integrations/google/callback
RANKSEO_TOKEN_ENCRYPTION_KEY=<generate once, see below>
```

Generate the encryption key once and never rotate it casually (rotating
it makes every already-stored refresh token unreadable, forcing every
connected user to reconnect):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Restart the API. The Integrations screen will now offer "Connect
Google" instead of showing the missing-configuration notice.

## 6. Connect, authorise, and verify — and what "verify" actually means here

1. From the Integrations screen, click **Connect Google**. This starts
   a real OAuth authorization-code flow with PKCE
   (`gsc/oauth.py::build_authorize_url`), with `state` bound to the
   authenticated user's session and a short expiry — a stolen or replayed
   `state` value cannot be used to hijack the connection.
2. Sign in with the Google account that has access to the target Search
   Console property, and approve the requested read-only scope.
3. Back on RankSEO, the Integrations screen lists every property the
   connected account can access. **Selecting one here is not the same
   as authorising RankSEO to crawl or analyse that site** — a site must
   *also* go through RankSEO's own verification (`docs/architecture.md`,
   README "Verifying a real website"), and the owner must separately
   tick "I am authorised to have RankSEO analyse this website." Google
   account access alone is never treated as sufficient authorisation —
   this is enforced in code, not just documented as a policy.
4. Once both are true, a sync can be queued (dashboard "Sync now", or
   it runs automatically if the site's integration is already connected
   when a scheduled sync fires) and real Search Console data starts
   flowing into `search_site_daily` / `search_page_daily` /
   `search_page_query_daily`.

### Token handling (what the code actually does, for your own confidence before going live)

- Refresh tokens are **encrypted at rest** with the Fernet key from step
  5 (`IntegrationConnection.refresh_token_encrypted`) — never stored
  plaintext, never logged.
- Access tokens are refreshed automatically before they expire
  (`gsc/oauth.py::current_access_token`); a refresh failure marks the
  connection `error`, surfaced on the Integrations screen with the
  actual Google error message, not a silent failure.
- **Disconnect** revokes the connection on RankSEO's side immediately
  (status → `disconnected`, tokens cleared) and is independent of
  whether Google's own token-revocation call succeeds — a user must be
  able to disconnect even if Google's API is briefly unavailable.
- If the Google account owner revokes access from their own Google
  Account settings instead of through RankSEO, the next refresh attempt
  fails and the connection surfaces as `error` with Google's own denial
  reason — RankSEO has no way to detect a Google-side revocation before
  that next attempt, which is an inherent property of OAuth, not a gap
  in this implementation.

### What has actually been verified, and what has not

**Automated tests (verified, repeatable, run in CI)**: the entire OAuth
contract — state generation/validation/expiry, PKCE, the authorize-URL
shape, token exchange, refresh, encryption/decryption round-trip,
property listing, reconnect/disconnect — is tested against a **mocked
HTTP transport** standing in for Google's own endpoints (32 tests in
`apps/api/tests/test_google_contract.py`). These tests prove the code
behaves correctly for every response shape Google's API documentation
describes, including error responses, without needing a real Google
account.

**Not verified, and will not be claimed as verified without doing it
for real**: a live, end-to-end OAuth grant against a real Google Cloud
project, a real consenting Google account, and a real Search Console
property. This requires actual credentials this development environment
does not have. Before relying on this integration for Customer Zero,
someone with access to a real Google Cloud project and a real verified
Search Console property must walk through steps 1-6 above for real and
confirm: the consent screen appears correctly, the callback completes,
properties list correctly, a sync pulls real rows, and a token refresh
succeeds after the initial access token's short lifetime expires. Record
the result (pass/fail, and the exact Google Cloud project/property used)
in `docs/BUILD_STATUS.md` once done — do not mark this "done" until that
real run has actually happened.

## 7. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| "Connect Google" button missing | One of the four env vars unset | Integrations screen shows exactly which one |
| Redirect URI mismatch error from Google | `RANKSEO_GOOGLE_REDIRECT_URI` doesn't exactly match the Cloud Console entry | Copy the exact URI the Integrations screen displays into Cloud Console, scheme and path included |
| "This app isn't verified" warning from Google | Consent screen not yet Google-verified, and the signing-in account isn't a listed test user | Add the account as a test user (§3), or complete Google's verification review for production use |
| Connection shows `error` after working previously | Refresh token revoked (user revoked from their Google Account, or it genuinely expired from long inactivity) | Disconnect and reconnect from the Integrations screen |
| Sync queued but no rows appear | Property selected doesn't match the verified site's exact origin/prefix, or Search Console itself has no data yet for the queried date range | Confirm the exact property string (`sc-domain:` vs URL-prefix) matches; Search Console typically has a few days' reporting lag regardless (see `docs/CUSTOMER_ZERO.md`'s experiment framework for why this matters for timing) |
| `invalid_grant` on refresh | Refresh token revoked, expired from inactivity, or the OAuth client itself was deleted/regenerated in Cloud Console | Reconnect; if it recurs immediately, confirm the Cloud Console client ID/secret in `.env` still match a live client |
