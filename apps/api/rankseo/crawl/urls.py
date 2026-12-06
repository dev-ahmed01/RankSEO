"""Conservative URL normalisation and scope rules.

Normalisation deliberately preserves significant query parameters: two URLs that
differ only by a tracking parameter collapse, but ``?page=2`` or ``?id=7`` do not.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

DEFAULT_PORTS = {"http": 80, "https": 443}

# Parameters known to carry no server-side meaning.
TRACKING_PARAMS = frozenset(
    {
        "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
        "utm_source_platform", "utm_creative_format", "utm_marketing_tactic",
        "gclid", "gclsrc", "dclid", "wbraid", "gbraid", "fbclid", "msclkid", "twclid",
        "mc_cid", "mc_eid", "igshid", "ttclid", "li_fat_id", "vero_id", "_hsenc", "_hsmi",
        "hsa_acc", "hsa_cam", "hsa_grp", "hsa_ad", "hsa_src", "hsa_tgt", "hsa_kw", "hsa_mt",
        "hsa_net", "hsa_ver", "yclid", "ref_src", "ref_url", "s_kwcid", "_ga", "_gl",
    }
)

NON_PAGE_EXTENSIONS = frozenset(
    {
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp", ".tiff",
        ".css", ".js", ".mjs", ".map", ".json", ".xml", ".rss", ".atom",
        ".pdf", ".zip", ".gz", ".tar", ".rar", ".7z", ".dmg", ".exe", ".msi", ".apk",
        ".mp3", ".mp4", ".m4a", ".m4v", ".mov", ".avi", ".webm", ".wav", ".ogg", ".flac",
        ".woff", ".woff2", ".ttf", ".otf", ".eot", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".csv", ".txt",
    }
)


class UrlError(ValueError):
    pass


def _idna_host(host: str) -> str:
    host = host.strip().rstrip(".").lower()
    if not host:
        raise UrlError("Missing host")
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        # Already-ASCII punycode or a literal IP; keep the lowered form.
        return host


def normalise_url(raw: str, *, drop_tracking: bool = True) -> str:
    """Return a canonical absolute http(s) URL.

    - lower-cases scheme and host, strips the default port and any fragment
    - removes userinfo (credentials in URLs are rejected elsewhere)
    - percent-encoding is normalised, path kept case-sensitive
    - query parameters are kept and sorted, minus known tracking parameters
    """
    if not raw or not isinstance(raw, str):
        raise UrlError("Empty URL")
    candidate = raw.strip()
    if "\n" in candidate or "\r" in candidate or "\t" in candidate:
        raise UrlError("URL contains control characters")
    parts = urlsplit(candidate)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise UrlError(f"Unsupported scheme: {scheme or '(none)'}")
    if "@" in (parts.netloc or ""):
        raise UrlError("Credentials in URL are not allowed")
    host = _idna_host(parts.hostname or "")
    port = parts.port
    netloc = f"[{host}]" if ":" in host else host
    if port and port != DEFAULT_PORTS[scheme]:
        if not 1 <= port <= 65535:
            raise UrlError("Invalid port")
        netloc = f"{netloc}:{port}"

    path = parts.path or "/"
    # Normalise percent-encoding without touching reserved delimiters.
    path = quote(unquote(path), safe="/%:@!$&'()*+,;=~-._")
    if not path.startswith("/"):
        path = "/" + path
    while "//" in path:
        path = path.replace("//", "/")

    query = ""
    if parts.query:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        if drop_tracking:
            pairs = [(k, v) for k, v in pairs if k.lower() not in TRACKING_PARAMS]
        if pairs:
            query = urlencode(sorted(pairs), doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def try_normalise(raw: str) -> str | None:
    try:
        return normalise_url(raw)
    except UrlError:
        return None


def resolve_link(base_url: str, href: str) -> str | None:
    """Resolve a possibly relative href against a base URL; None when unusable."""
    if not href:
        return None
    href = href.strip()
    lowered = href.lower()
    if not href or href.startswith("#"):
        return None
    if lowered.startswith(("mailto:", "tel:", "javascript:", "data:", "sms:", "ftp:", "file:", "about:")):
        return None
    try:
        return normalise_url(urljoin(base_url, href))
    except UrlError:
        return None


def origin_of(url: str) -> str:
    parts = urlsplit(normalise_url(url))
    return f"{parts.scheme}://{parts.netloc}"


def host_of(url: str) -> str:
    return urlsplit(normalise_url(url)).hostname or ""


def path_of(url: str) -> str:
    parts = urlsplit(normalise_url(url))
    return parts.path + (f"?{parts.query}" if parts.query else "")


def build_url_prefix(raw: str) -> str:
    """Normalise a user-supplied authorised prefix to ``scheme://host[:port]/path/``."""
    normalised = normalise_url(raw)
    parts = urlsplit(normalised)
    path = parts.path or "/"
    if not path.endswith("/"):
        path = path.rsplit("/", 1)[0] + "/" if "/" in path[1:] else "/"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def property_key_for(url_prefix: str) -> str:
    parts = urlsplit(url_prefix)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def is_in_scope(url: str, url_prefix: str) -> bool:
    """True when ``url`` sits inside the authorised prefix (same scheme/host/port)."""
    try:
        target = urlsplit(normalise_url(url))
    except UrlError:
        return False
    scope = urlsplit(url_prefix)
    if target.scheme != scope.scheme or target.netloc != scope.netloc:
        return False
    scope_path = scope.path or "/"
    return target.path.startswith(scope_path) or target.path + "/" == scope_path


def looks_like_page(url: str) -> bool:
    """Filter obvious non-HTML assets before spending a request."""
    path = urlsplit(url).path.lower()
    dot = path.rfind(".")
    if dot == -1 or "/" in path[dot:]:
        return True
    return path[dot:] not in NON_PAGE_EXTENSIONS
