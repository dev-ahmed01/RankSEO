"""SSRF-hardened outbound HTTP fetching.

Every outbound request to a customer-controlled address goes through
:func:`safe_fetch`. Guarantees:

* only ``http``/``https``; HTTP is rejected unless explicitly allowed in config
* no credentials in URL, no non-standard ports below/above valid range
* DNS is resolved once, **every** returned address is validated, and the socket
  is pinned to a validated address (``sni_hostname`` keeps TLS verification on
  the real hostname). This closes the DNS-rebinding window between check and use
* private, loopback, link-local, reserved, multicast, shared (CGNAT),
  IPv4-mapped/compatible IPv6, NAT64 and unique-local addresses are blocked, as
  are the well-known cloud metadata endpoints
* redirects are followed manually; each hop is re-validated from scratch
* response size, decompressed size and read time are bounded
"""

from __future__ import annotations

import ipaddress
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..config import get_settings
from .urls import UrlError, normalise_url

METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal", "metadata.goog", "metadata", "instance-data",
        "169.254.169.254", "fd00:ec2::254", "100.100.100.200",
    }
)

BLOCKED_NETWORKS_V4 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
        "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16",
        "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
        "255.255.255.255/32",
    )
)

BLOCKED_NETWORKS_V6 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "::/128", "::1/128", "::ffff:0:0/96", "::/96", "64:ff9b::/96", "100::/64",
        "2001:db8::/32", "fc00::/7", "fe80::/10", "ff00::/8",
    )
)

ALLOWED_PORTS = frozenset({80, 443, 8080, 8443})

HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")


class BlockedRequestError(Exception):
    """Raised when a URL or resolved address is not allowed to be fetched."""

    def __init__(self, message: str, *, reason: str = "blocked") -> None:
        super().__init__(message)
        self.reason = reason


class ResponseTooLargeError(Exception):
    pass


@dataclass(slots=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    text: str
    elapsed_ms: int
    redirect_chain: list[str] = field(default_factory=list)
    truncated: bool = False
    resolved_ip: str | None = None

    @property
    def content_type(self) -> str:
        return (self.headers.get("content-type") or "").split(";")[0].strip().lower()

    @property
    def is_html(self) -> bool:
        return self.content_type in HTML_CONTENT_TYPES


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """Return a reason string when the address must not be contacted."""
    if ip.version == 4:
        for net in BLOCKED_NETWORKS_V4:
            if ip in net:
                return f"blocked IPv4 range {net}"
    else:
        if ip.ipv4_mapped is not None:
            return "IPv4-mapped IPv6 address"
        if getattr(ip, "sixtofour", None) is not None:
            return "6to4 tunnelled address"
        if getattr(ip, "teredo", None) is not None:
            return "Teredo tunnelled address"
        for net in BLOCKED_NETWORKS_V6:
            if ip in net:
                return f"blocked IPv6 range {net}"
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
        return "private, loopback, link-local, multicast or reserved address"
    if ip.is_unspecified:
        return "unspecified address"
    return None


def validate_public_ip(raw_ip: str, *, allow_private: bool | None = None) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    settings = get_settings()
    allow_private = settings.crawl_allow_private_hosts if allow_private is None else allow_private
    ip = ipaddress.ip_address(raw_ip)
    if str(ip) in METADATA_HOSTS:
        raise BlockedRequestError(f"{ip} is a cloud metadata endpoint", reason="metadata_endpoint")
    reason = _is_blocked_ip(ip)
    if reason and not allow_private:
        raise BlockedRequestError(f"{ip} is not publicly routable: {reason}", reason="private_address")
    return ip


def validate_url(url: str, *, allow_http: bool | None = None) -> tuple[str, str, int]:
    """Validate scheme/host/port. Returns ``(normalised_url, host, port)``."""
    settings = get_settings()
    allow_http = (settings.crawl_allow_http or settings.crawl_allow_private_hosts) if allow_http is None else allow_http
    try:
        normalised = normalise_url(url)
    except UrlError as exc:
        raise BlockedRequestError(str(exc), reason="invalid_url") from exc
    parts = urlsplit(normalised)
    if parts.scheme == "http" and not allow_http:
        raise BlockedRequestError("Only HTTPS URLs may be fetched", reason="scheme_not_allowed")
    host = parts.hostname or ""
    if not host:
        raise BlockedRequestError("URL has no host", reason="invalid_url")
    if host.lower() in METADATA_HOSTS:
        raise BlockedRequestError(f"{host} is a metadata endpoint", reason="metadata_endpoint")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise BlockedRequestError(f"Port {port} is not allowed", reason="port_not_allowed")
    return normalised, host, port


def resolve_and_validate(host: str, port: int, *, allow_private: bool | None = None) -> list[tuple[int, str]]:
    """Resolve ``host`` and validate every address. Returns ``[(family, ip), ...]``.

    A single disallowed address fails the whole resolution: a hostname that
    resolves to both a public and a private address is a rebinding attempt.
    """
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise BlockedRequestError(f"DNS resolution failed for {host}", reason="dns_failure") from exc
    if not infos:
        raise BlockedRequestError(f"DNS returned no addresses for {host}", reason="dns_failure")
    validated: list[tuple[int, str]] = []
    seen: set[str] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        raw_ip = sockaddr[0]
        validate_public_ip(raw_ip, allow_private=allow_private)
        if raw_ip not in seen:
            seen.add(raw_ip)
            validated.append((family, raw_ip))
    return validated


def _pinned_url(normalised: str, ip: str, port: int) -> str:
    parts = urlsplit(normalised)
    literal = f"[{ip}]" if ":" in ip else ip
    default_port = 443 if parts.scheme == "https" else 80
    netloc = literal if port == default_port else f"{literal}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))


def _read_bounded(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """Read a streamed response, bounding both wire and decompressed size."""
    chunks: list[bytes] = []
    total = 0
    truncated = False
    for chunk in response.iter_bytes(chunk_size=65536):
        total += len(chunk)
        if total > max_bytes:
            keep = max_bytes - (total - len(chunk))
            if keep > 0:
                chunks.append(chunk[:keep])
            truncated = True
            break
        chunks.append(chunk)
    return b"".join(chunks), truncated


def safe_fetch(
    url: str,
    *,
    method: str = "GET",
    client: httpx.Client | None = None,
    user_agent: str | None = None,
    timeout: float | None = None,
    max_bytes: int | None = None,
    max_redirects: int | None = None,
    accept: str = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    allow_http: bool | None = None,
    allow_private: bool | None = None,
) -> FetchResult:
    """Fetch a customer-controlled URL with full SSRF protection.

    ``client`` is only injected by tests (a mock transport); the security checks
    below run identically either way, so fixtures cannot weaken production
    controls.
    """
    settings = get_settings()
    timeout = settings.crawl_timeout_seconds if timeout is None else timeout
    max_bytes = settings.crawl_max_response_bytes if max_bytes is None else max_bytes
    max_redirects = settings.crawl_max_redirects if max_redirects is None else max_redirects
    user_agent = user_agent or settings.crawl_user_agent

    owns_client = client is None
    http = client or httpx.Client(
        follow_redirects=False,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 10.0)),
        limits=httpx.Limits(max_connections=settings.crawl_concurrency, max_keepalive_connections=2),
        trust_env=False,
    )
    started = time.perf_counter()
    redirect_chain: list[str] = []
    current = url
    try:
        for hop in range(max_redirects + 1):
            normalised, host, port = validate_url(current, allow_http=allow_http)
            addresses = resolve_and_validate(host, port, allow_private=allow_private)
            family, ip = addresses[0]
            request_url = _pinned_url(normalised, ip, port)
            host_header = host if port in (80, 443) else f"{host}:{port}"
            headers = {
                "User-Agent": user_agent,
                "Accept": accept,
                "Accept-Encoding": "gzip, deflate",
                "Host": host_header,
                "Connection": "close",
            }
            request = http.build_request(
                method,
                request_url,
                headers=headers,
                extensions={"sni_hostname": host},
            )
            response = http.send(request, stream=True, follow_redirects=False)
            try:
                declared = response.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise ResponseTooLargeError(
                        f"{normalised} declares {declared} bytes, over the {max_bytes} byte limit"
                    )
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise BlockedRequestError("Redirect without Location header", reason="bad_redirect")
                    from urllib.parse import urljoin

                    next_url = urljoin(normalised, location)
                    redirect_chain.append(normalised)
                    if hop == max_redirects:
                        raise BlockedRequestError(
                            f"Exceeded {max_redirects} redirects", reason="too_many_redirects"
                        )
                    current = next_url
                    continue
                body, truncated = _read_bounded(response, max_bytes)
            finally:
                response.close()

            text = ""
            if body:
                encoding = response.encoding or "utf-8"
                try:
                    text = body.decode(encoding, errors="replace")
                except LookupError:
                    text = body.decode("utf-8", errors="replace")
            return FetchResult(
                requested_url=normalise_url(url),
                final_url=normalised,
                status_code=response.status_code,
                headers={k.lower(): v for k, v in response.headers.items()},
                body=body,
                text=text,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                redirect_chain=redirect_chain,
                truncated=truncated,
                resolved_ip=ip,
            )
        raise BlockedRequestError("Redirect loop", reason="too_many_redirects")  # pragma: no cover
    finally:
        if owns_client:
            http.close()
