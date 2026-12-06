"""Site ownership verification.

Three methods are supported:

``well_known``       fetch ``https://host/.well-known/rankseo-site-verification.txt``
                     and compare its contents to the issued token
``dns_txt``          look for ``rankseo-site-verification=<token>`` in the
                     domain's TXT records
``google_property``  the connected Google account holds a Search Console
                     property covering this site **and** an owner has ticked the
                     explicit authorisation box

Verification fetches use exactly the same SSRF-hardened path as the crawler:
there is no "verification mode" that relaxes the network controls.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crawl.netguard import BlockedRequestError, ResponseTooLargeError, safe_fetch
from ..crawl.urls import host_of, origin_of
from ..db import utcnow
from ..models import Site, VerificationChallenge
from ..security import generate_token

log = logging.getLogger(__name__)

WELL_KNOWN_PATH = "/.well-known/rankseo-site-verification.txt"
DNS_RECORD_PREFIX = "rankseo-site-verification="
CHALLENGE_TTL_DAYS = 14
MAX_VERIFY_BYTES = 4096

METHOD_WELL_KNOWN = "well_known"
METHOD_DNS_TXT = "dns_txt"
METHOD_GOOGLE = "google_property"
METHODS = (METHOD_WELL_KNOWN, METHOD_DNS_TXT, METHOD_GOOGLE)


@dataclass(slots=True)
class VerificationInstructions:
    method: str
    token: str
    expected_value: str
    location: str
    instructions: str
    expires_at: str


@dataclass(slots=True)
class VerificationResult:
    verified: bool
    method: str
    detail: str
    observed: str | None = None


class VerificationError(Exception):
    pass


def issue_challenge(session: Session, site: Site, method: str) -> VerificationChallenge:
    if method not in METHODS:
        raise VerificationError(f"Unsupported verification method: {method}")
    existing = session.execute(
        select(VerificationChallenge).where(
            VerificationChallenge.site_id == site.id,
            VerificationChallenge.workspace_id == site.workspace_id,
            VerificationChallenge.method == method,
            VerificationChallenge.status == "pending",
        )
    ).scalar_one_or_none()
    if existing is not None and existing.expires_at > utcnow():
        return existing
    if existing is not None:
        existing.status = "expired"

    token = f"rankseo-{generate_token(18)}"
    challenge = VerificationChallenge(
        workspace_id=site.workspace_id,
        site_id=site.id,
        method=method,
        token=token,
        expected_value=token if method != METHOD_DNS_TXT else f"{DNS_RECORD_PREFIX}{token}",
        expires_at=utcnow() + timedelta(days=CHALLENGE_TTL_DAYS),
    )
    session.add(challenge)
    session.flush()
    return challenge


def instructions_for(site: Site, challenge: VerificationChallenge) -> VerificationInstructions:
    host = host_of(site.origin)
    if challenge.method == METHOD_WELL_KNOWN:
        location = origin_of(site.origin).rstrip("/") + WELL_KNOWN_PATH
        text = (
            f"Create a plain-text file served at {location} whose entire contents are the token "
            "below, then run the check. The file must be served over HTTPS with a 200 response."
        )
    elif challenge.method == METHOD_DNS_TXT:
        location = f"TXT record on {host}"
        text = (
            f"Add a DNS TXT record on {host} with the value below, wait for it to propagate, "
            "then run the check."
        )
    else:
        location = "Google Search Console property"
        text = (
            "Connect a Google account that holds a Search Console property covering this site, "
            "then confirm in writing that you are authorised to have RankSEO analyse it. "
            "Google property permission alone is not treated as authorisation."
        )
    return VerificationInstructions(
        method=challenge.method,
        token=challenge.token,
        expected_value=challenge.expected_value,
        location=location,
        instructions=text,
        expires_at=challenge.expires_at.isoformat(),
    )


def check_well_known(site: Site, challenge: VerificationChallenge, *, client: httpx.Client | None = None) -> VerificationResult:
    url = origin_of(site.origin).rstrip("/") + WELL_KNOWN_PATH
    try:
        result = safe_fetch(
            url,
            client=client,
            max_bytes=MAX_VERIFY_BYTES,
            accept="text/plain,*/*",
            max_redirects=2,
        )
    except (BlockedRequestError, ResponseTooLargeError) as exc:
        return VerificationResult(False, challenge.method, f"Could not fetch {url}: {exc}")
    except httpx.HTTPError as exc:
        return VerificationResult(
            False, challenge.method, f"Could not fetch {url}: {type(exc).__name__}"
        )
    if result.status_code != 200:
        return VerificationResult(
            False, challenge.method, f"{url} returned HTTP {result.status_code}; expected 200."
        )
    observed = (result.text or "").strip()
    if observed == challenge.token:
        return VerificationResult(True, challenge.method, f"Token matched at {url}.", observed[:120])
    return VerificationResult(
        False,
        challenge.method,
        f"{url} did not contain the expected token.",
        observed[:120],
    )


def check_dns_txt(site: Site, challenge: VerificationChallenge, *, resolver=None) -> VerificationResult:
    host = host_of(site.origin)
    records = _lookup_txt(host, resolver=resolver)
    if records is None:
        return VerificationResult(
            False,
            challenge.method,
            "DNS TXT lookup is unavailable in this environment. Install 'dnspython' "
            "(pip install dnspython) or use the .well-known file method instead.",
        )
    for record in records:
        if record.strip().strip('"') == challenge.expected_value:
            return VerificationResult(True, challenge.method, f"TXT record found on {host}.")
    return VerificationResult(
        False,
        challenge.method,
        f"No matching TXT record on {host}. Found {len(records)} record(s); DNS changes can take time to propagate.",
    )


def _lookup_txt(host: str, *, resolver=None) -> list[str] | None:
    if resolver is not None:
        return resolver(host)
    try:
        import dns.resolver  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        answers = dns.resolver.resolve(host, "TXT", lifetime=10.0)
    except Exception:  # noqa: BLE001 - any resolver failure
        return []
    out: list[str] = []
    for answer in answers:
        try:
            out.append(b"".join(answer.strings).decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            continue
    return out


def check_google_property(
    site: Site, challenge: VerificationChallenge, *, available_properties: list[str]
) -> VerificationResult:
    if not site.authorisation_confirmed:
        return VerificationResult(
            False,
            challenge.method,
            "Google property permission is present but explicit authorisation has not been "
            "confirmed by an owner. Both are required.",
        )
    candidates = _google_property_candidates(site)
    for property_id in available_properties:
        if property_id in candidates:
            return VerificationResult(
                True,
                challenge.method,
                f"Connected Google account holds property {property_id} and an owner confirmed authorisation.",
                property_id,
            )
    return VerificationResult(
        False,
        challenge.method,
        "The connected Google account holds no Search Console property covering this site. "
        f"Looked for: {', '.join(sorted(candidates))}.",
    )


def _google_property_candidates(site: Site) -> set[str]:
    parts = urlsplit(site.url_prefix)
    host = parts.hostname or ""
    bare = host[4:] if host.startswith("www.") else host
    return {
        f"sc-domain:{host}",
        f"sc-domain:{bare}",
        site.url_prefix,
        site.url_prefix.rstrip("/") + "/",
        f"{parts.scheme}://{parts.netloc}/",
    }


def apply_result(
    session: Session,
    site: Site,
    challenge: VerificationChallenge,
    result: VerificationResult,
) -> VerificationChallenge:
    challenge.attempts += 1
    if result.verified:
        challenge.status = "verified"
        challenge.verified_at = utcnow()
        challenge.last_error = None
        site.is_verified = True
        site.verified_at = utcnow()
        site.verification_method = challenge.method
    else:
        challenge.status = "pending"
        challenge.last_error = result.detail[:2000]
    session.flush()
    return challenge
