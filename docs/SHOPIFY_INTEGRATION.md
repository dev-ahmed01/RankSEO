# Shopify Integration (Phase 11.5)

## Why this is a documented exception to Phase 5's "strict pull" design

Every other RankSEO connector (Next.js/Node, WordPress) works by the
customer's own server polling a signed manifest and applying it
locally — RankSEO never sends a write request to the customer's
infrastructure. Shopify's platform does not support that model: a
merchant's storefront theme cannot be modified by an installed app to
poll an arbitrary external manifest on its own schedule the way a
self-hosted site can. Shopify apps work by the opposite flow — the
merchant installs the app via Shopify's own OAuth, and the app then
**pushes** approved changes through Shopify's documented Admin API
using the resulting access token. `rankseo/integrations/shopify.py` and
`shopify_publish.py` implement exactly that, and only that: no code
anywhere in this integration writes anything beyond the two documented,
narrow SEO metafields (`metafields_global_title_tag`,
`metafields_global_description_tag`) on a product or page — never
product content, never arbitrary metafields.

**Not live-verified.** No real Shopify Partner account or development
store exists in this environment. Every piece is implemented against
Shopify's documented, versioned (`2024-01`) REST Admin API shape and
contract-tested against a mocked HTTP transport
(`test_shopify_integration.py`) — the same honesty standard already
applied to GSC and GA4. Do not claim Shopify App Store approval or
live-store validation anywhere this integration is referenced.

## What's implemented

- **OAuth install flow**: `build_install_url` builds the
  shop-specific authorize URL with the documented scopes
  (`read_products,write_products,read_content,write_content`).
  `verify_callback_hmac` implements Shopify's own documented callback-
  authenticity check (HMAC-SHA256 over the sorted query string, using
  the app's client secret) — this is Shopify's own mechanism, not
  invented here. `exchange_code` completes the token exchange. The
  resulting access token is stored exactly like every other credential
  in this codebase — encrypted at rest (`security.encrypt_secret`),
  reusing the existing `IntegrationConnection` table
  (`provider="shopify"`), no new credential-storage mechanism.
- **Version history and rollback, because Shopify has none of its
  own for these fields**: `ShopifyResourceVersion` stores the exact
  previous and new value of both metafields on every change.
  `shopify_publish.apply_seo_change` reads the current value *before*
  writing the new one, so rollback (`shopify_publish.rollback`) is
  simply writing the stored previous value back through the identical
  update call — proven directly by
  `test_apply_and_rollback_records_version_history`, which applies a
  real (mocked-transport) change and then rolls it back, checking the
  mock server's own state reverted.
- **Deployment verification**: `get_product_seo`/`get_page_seo` read
  the live value back after a write — the same "read what was actually
  applied, don't just trust the request succeeded" discipline Phase 5's
  verification step uses for the Next.js connector.

## What's not implemented this batch

- Collection SEO (the model and `resource_type` support `"collection"`;
  the Admin API client only has product/page methods wired — adding a
  `get_collection_seo`/`update_collection_seo` pair is a direct copy of
  the existing page methods against the `/custom_collections/{id}.json`
  or `/smart_collections/{id}.json` endpoint, not attempted here given
  remaining session scope).
- A Shopify-side webhook listener (e.g. `app/uninstalled`) to detect
  and react to the merchant removing the app — `IntegrationConnection`
  would need its status updated on that event; not built.
- Any UI for this integration — the backend contract exists and is
  tested; a Shopify-specific dashboard screen was not built this batch,
  tracked alongside the other frontend gaps in
  `docs/FEATURE_COMPLETENESS.md`.

## Required before claiming live validation

1. A real Shopify Partner account and a development store.
2. Install the app for real via the OAuth flow; confirm the callback's
   HMAC verifies against a genuine Shopify-signed request (not just the
   unit test's synthetic one).
3. Apply a real SEO change to a real product/page in the dev store;
   confirm it renders in Shopify's own admin and storefront.
4. Roll it back; confirm the original value is restored.

None of this has been done yet.
