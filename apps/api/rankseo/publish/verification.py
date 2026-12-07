"""Phase 5.7 — deployment verification.

Reuses the *exact* SSRF-hardened fetch path the crawler uses
(:func:`rankseo.crawl.netguard.safe_fetch`) and the same HTML extractor
(:func:`rankseo.crawl.extract.extract_page`) — there is no separate,
possibly-weaker fetch path for verification, exactly as there is none for
site-ownership verification in Phase 2.

Six states are kept explicitly distinct (never collapsed into one
"deployed" flag), per the build contract:

1. Approved — a human (or policy automation) approved the candidate.
2. Published by RankSEO — a signed manifest carrying it exists.
3. Acknowledged by connector — the connector's heartbeat/ack confirms it
   fetched and applied that manifest version (``MetadataVersion.state ==
   "acknowledged"``, set by the connector-facing ack endpoint, not here).
4. Verified in website HTML — *this module's* result: RankSEO independently
   crawled the live URL and confirms the expected title/description are
   actually being served.
5. Google recrawl pending — Google has not yet re-crawled the URL since the
   change (not tracked as a boolean anywhere; the UI labels it "unknown"
   until a future crawl of this same URL by RankSEO's own crawler shows the
   new content, which is itself still not evidence of Google's own crawl).
6. Google indexing/observation status unknown — ``Page.google_index_status``
   stays whatever it already was; this module never sets it, and nothing in
   RankSEO ever claims an HTML deployment means Google has indexed or
   displayed the change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx
from sqlalchemy.orm import Session

from ..crawl.extract import extract_page
from ..crawl.netguard import BlockedRequestError, ResponseTooLargeError, safe_fetch
from ..db import utcnow
from ..models import VERSION_VERIFIED, DeploymentVerificationResult, MetadataVersion, Page

TITLE_TAG_PATTERN = re.compile(r"<title[^>]*>", re.IGNORECASE)
DESCRIPTION_META_PATTERN = re.compile(
    r'<meta\s+[^>]*name=["\']description["\'][^>]*>', re.IGNORECASE
)


@dataclass(slots=True)
class VerificationOutcome:
    passed: bool
    http_status: int | None = None
    observed_title: str | None = None
    observed_description: str | None = None
    title_matches: bool | None = None
    description_matches: bool | None = None
    canonical_unchanged: bool | None = None
    robots_unchanged: bool | None = None
    duplicate_or_conflicting: bool = False
    issues: list[str] = field(default_factory=list)
    error: str | None = None


def _normalise(text: str | None) -> str:
    return " ".join((text or "").split()).strip().lower()


def verify_deployment(
    session: Session, *, metadata_version: MetadataVersion, http_client: httpx.Client | None = None
) -> DeploymentVerificationResult:
    """``http_client`` is only ever injected by tests (a mock transport, the
    identical pattern the crawler's own tests use) — the SSRF checks inside
    ``safe_fetch`` still run for real against whatever DNS resolves, so a
    test fixture can never weaken what production enforces."""
    page = session.get(Page, metadata_version.page_id)
    outcome = VerificationOutcome(passed=False)

    try:
        result = safe_fetch(metadata_version.page_url, client=http_client)
    except (BlockedRequestError, ResponseTooLargeError) as exc:
        outcome.error = f"{type(exc).__name__}: {exc}"
        outcome.issues.append("fetch_blocked_or_oversized")
        return _persist(session, metadata_version, outcome)
    except Exception as exc:  # noqa: BLE001 - a network failure must still produce a stored result
        outcome.error = f"{type(exc).__name__}: {exc}"
        outcome.issues.append("fetch_failed")
        return _persist(session, metadata_version, outcome)

    outcome.http_status = result.status_code
    if result.status_code != 200:
        outcome.issues.append(f"unexpected_http_status_{result.status_code}")
        return _persist(session, metadata_version, outcome)
    if result.content_type not in ("text/html", "application/xhtml+xml"):
        outcome.issues.append("response_not_html")
        return _persist(session, metadata_version, outcome)

    extract = extract_page(
        result.text, final_url=result.final_url, url_prefix=metadata_version.page_url, status_code=result.status_code,
        headers=result.headers,
    )
    outcome.observed_title = extract.title
    outcome.observed_description = extract.meta_description
    outcome.title_matches = _normalise(extract.title) == _normalise(metadata_version.published_title)
    outcome.description_matches = _normalise(extract.meta_description) == _normalise(metadata_version.published_description)

    if page is not None:
        if page.canonical_url:
            outcome.canonical_unchanged = _normalise(extract.canonical_url) == _normalise(page.canonical_url)
        if page.robots_meta:
            outcome.robots_unchanged = _normalise(extract.robots_meta) == _normalise(page.robots_meta)

    title_count = len(TITLE_TAG_PATTERN.findall(result.text))
    description_count = len(DESCRIPTION_META_PATTERN.findall(result.text))
    outcome.duplicate_or_conflicting = title_count > 1 or description_count > 1
    if outcome.duplicate_or_conflicting:
        outcome.issues.append(f"duplicate_elements_title={title_count}_description={description_count}")

    if not outcome.title_matches:
        outcome.issues.append("title_mismatch")
    if not outcome.description_matches:
        outcome.issues.append("description_mismatch")
    if outcome.canonical_unchanged is False:
        outcome.issues.append("canonical_changed_unexpectedly")
    if outcome.robots_unchanged is False:
        outcome.issues.append("robots_directive_changed_unexpectedly")

    outcome.passed = (
        outcome.title_matches and outcome.description_matches
        and outcome.canonical_unchanged is not False and outcome.robots_unchanged is not False
        and not outcome.duplicate_or_conflicting
    )
    return _persist(session, metadata_version, outcome)


def _persist(session: Session, metadata_version: MetadataVersion, outcome: VerificationOutcome) -> DeploymentVerificationResult:
    row = DeploymentVerificationResult(
        workspace_id=metadata_version.workspace_id, metadata_version_id=metadata_version.id,
        http_status=outcome.http_status, observed_title=outcome.observed_title, observed_description=outcome.observed_description,
        title_matches=outcome.title_matches, description_matches=outcome.description_matches,
        canonical_unchanged=outcome.canonical_unchanged, robots_unchanged=outcome.robots_unchanged,
        duplicate_or_conflicting=outcome.duplicate_or_conflicting, passed=outcome.passed,
        issues=outcome.issues, error=outcome.error,
    )
    session.add(row)
    metadata_version.verification_result = {
        "passed": outcome.passed, "http_status": outcome.http_status, "issues": outcome.issues,
        "checked_at": utcnow().isoformat(),
    }
    if outcome.passed:
        metadata_version.state = VERSION_VERIFIED
        metadata_version.verified_at = utcnow()
    session.flush()
    return row
