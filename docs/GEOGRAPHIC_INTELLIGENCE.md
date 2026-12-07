# Geographic Intelligence and Local SEO Readiness (Phase 9.5-9.7)

## The one thing this module exists to prove

CLAUDE.md's own worked example: a student-accommodation business that
excludes London must never treat London as a target, must never surface
it in generated metadata or location recommendations, and must still
**report** the unsupported demand, separately, without using it to
expand the service area. `test_geo_sync_excludes_london_even_with_highest_demand`
is written against exactly this: London is seeded as the single
highest-impression place name in the fixture, and the assertion is that
it still comes out `is_served=False`, `is_excluded=True`, with its real
`observed_impressions` preserved on the row (reported, never hidden) —
the exclusion is never implemented as "pretend the demand doesn't
exist," only as "never treat it as servable."

The companion fixture, the Bangalore virtual-office business, proves the
opposite direction isn't broken by the same code path:
`test_geo_sync_bangalore_virtual_office_is_served_not_excluded` confirms
a legitimately served city is never caught by the exclusion logic.

## 9.5 — Geographic entities: a recomputed view, not a new raw dataset

CLAUDE.md asks for a geographic entity model and a business location
registry. The geographic-*entity* half is deliberately **not** a new
raw-data pipeline: `rankseo/geo/entities.py::sync_geographic_entities`
builds its `GeographicEntity` rows entirely from data two earlier
phases already extracted deterministically — `QueryCluster.geo_terms`
(Phase 3's own clustering) joined against the verified
`BusinessProfile.served_cities` / `excluded_locations` (Phase 1). It is
recomputed on every sync (replacing this site's rows, never
accumulating duplicates — `test_geo_sync_is_idempotent_not_duplicating_rows`),
because it is a *view* over demand that already lives in `QueryCluster`,
not a new source of truth.

`has_location_page` is a real check, not a guess: it scans the site's
own crawled pages for one whose title/H1/URL names the place (reusing
`intelligence.normalise.phrase_in_tokens`, the same ordered-subsequence
matcher Phase 3 already uses so "new york" never matches "york new").

`BusinessLocation` (9.5's "business location records") is the genuinely
new raw data this phase adds: verified physical/served addresses, with
an optional link to the crawled page that represents that location.
Nothing in `BusinessProfile` held a real address before this batch.

## 9.7 — Local SEO readiness

`rankseo/geo/local_seo.py::compute_local_seo_assessment` checks, for
every registered `BusinessLocation` with a linked page: does the page's
own title/H1 actually contain the business name (name consistency), does
it name the location's city (address consistency), and — if a phone
number is recorded — do the page's digits contain it (contact
consistency)? Each is a plain token/substring check against this site's
**own** crawled content; nothing here claims access to an external
Google Business Profile, and CLAUDE.md is explicit that fake live
profile monitoring must not be implemented — there is none.

A location with no linked page, or a site with zero registered
locations, produces an honest `issues` list (`location_missing_page:...`,
`no_business_locations_configured`) rather than a misleadingly perfect
score — `name_consistency_score`/`address_consistency_score`/
`contact_consistency_score` are `None` when there is nothing to check,
not zero.

## Not implemented, documented rather than silently skipped

A real Google Business Profile adapter (reading live GBP metrics) —
CLAUDE.md explicitly scopes this to "support legitimate future GBP
integration through an adapter," not build the adapter itself, since no
live credentials exist in this environment (the same outstanding
dependency as live Search Console OAuth).

## API and dashboard

`/sites/{id}/geo/entities`, `/sites/{id}/geo/locations` (CRUD),
`/sites/{id}/geo/local-seo` (latest assessment), `/sites/{id}/geo/sync`
(triggers the `geo_aeo_sync` job — recomputes geo entities, the local
SEO assessment, *and* the GEO/AEO readiness snapshot in one job, since
all three read the same underlying site state). The **Geographic
Intelligence** dashboard page shows local SEO scores, registered
locations, served locations with their observed demand, and — in its
own clearly-labelled section — excluded-location demand, so the
"reported separately" requirement is a real, visible UI section, not
just a database flag nobody sees.
