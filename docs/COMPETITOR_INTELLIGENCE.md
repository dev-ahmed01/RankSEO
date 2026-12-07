# Competitor Intelligence (Phase 9.1-9.3)

## Security first: this reuses the crawler's SSRF protections, not a new fetch path

`rankseo/competitive/monitor.py` does not implement its own HTTP logic.
Every competitor fetch goes through the exact same functions the site
crawler uses: `crawl.netguard.safe_fetch` (DNS-rebinding-safe, blocks
private/loopback/metadata addresses, bounds size/redirects/time),
`crawl.crawler.fetch_robots` (robots.txt respected before any page
fetch), and `crawl.extract.extract_page` (the same title/meta/heading/
JSON-LD extraction the site's own pages get). CLAUDE.md's instruction —
"local integration fixtures must not weaken production controls" — is
satisfied by construction: there is no separate, weaker code path to
weaken. `monitor_competitor` accepts an injectable `client` purely for
tests (an `httpx.MockTransport`, the identical pattern
`crawl.crawler.run_crawl` already uses) — the SSRF checks inside
`safe_fetch` run identically whether the client is real or mocked.

Only explicitly registered URLs are ever fetched
(`CompetitorDomain.monitoring_scope`, hard-capped at
`MAX_MONITORED_URLS = 20`). There is no discovery, no crawling beyond the
registered list, and no bypass of robots.txt, authentication, or a
CAPTCHA — `safe_fetch` has no such capability to begin with.

## What gets stored

`CompetitorPageSnapshot` per fetch: status code, title, meta description,
headings, JSON-LD types, word count, a content fingerprint, and a
`changed_from_previous` flag (set by comparing fingerprints against the
most recent prior snapshot of the same URL) — limited factual extracts
and fingerprints, per CLAUDE.md, not a full copy of the competitor's
page. Blocked-by-robots attempts are also recorded (`error:
"robots_disallow"`), so monitoring history shows what was *attempted*,
not only what succeeded.

## Competitive opportunities (9.3)

`rankseo/competitive/opportunities.py::detect_competitive_gaps` compares
a competitor's latest snapshot per URL (title + heading tokens) against
the **union of this site's own page title/H1 tokens**. Terms the
competitor's page uses that appear nowhere on the site become the
"missing terms" evidence for one `Opportunity` (`type="competitive_gap"`,
`kind="opportunity"`).

Two things are non-negotiable here, both tested directly:

1. **`confidence` is always `"low"` and `score` is always `None`.** A
   competitor having a page is evidence a *topic* exists, never evidence
   it ranks, converts, or drives traffic — CLAUDE.md is explicit about
   this, and the opportunity's own `explanation` text repeats it so a
   reviewer never has to go hunting for the caveat.
2. **`check_exclusions` runs on the missing terms before an opportunity
   is created.** If the "gap" is really just the competitor serving a
   market or service this business has explicitly excluded, nothing is
   created at all (`skipped_excluded`) — chasing a competitor into an
   excluded market is not relevance, it is the opposite of it.

## API and dashboard

`/sites/{id}/competitors` (CRUD), `/sites/{id}/competitors/{id}/monitor`
(triggers the `competitor_monitor` job, idempotency-keyed per
competitor), `/sites/{id}/competitors/{id}/snapshots` (history). The
**Competitors** dashboard page lets an editor register a competitor with
a bounded, newline-separated list of URLs to monitor, trigger monitoring
on demand, and view fetched snapshots including any error or
robots-block.

## Tests

`apps/api/tests/test_phase9_intelligence.py` — monitoring against a real
`httpx.MockTransport` (fetch + snapshot persisted, `last_monitored_at`
set), competitive gap creation with `confidence="low"`/`requires_review`/
`score=None`, and the exclusion-gate path. Reused the same DNS-faking
fixture pattern `test_crawler.py` already established, not a new
testing approach.
