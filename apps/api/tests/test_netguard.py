"""SSRF protections.

These tests assert the *blocking* behaviour directly, including the cases that
make a naive implementation exploitable: DNS rebinding, IPv4-mapped IPv6,
cloud metadata endpoints, credentials in URLs and redirect chains that leave
the public internet.
"""

from __future__ import annotations

import socket

import httpx
import pytest

from rankseo.crawl.netguard import (
    BlockedRequestError,
    ResponseTooLargeError,
    resolve_and_validate,
    safe_fetch,
    validate_public_ip,
    validate_url,
)


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1", "127.1.2.3", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254",
        "0.0.0.0", "100.64.1.1", "192.0.2.5", "224.0.0.1", "240.0.0.1", "255.255.255.255",
        "::1", "fe80::1", "fc00::1", "fd00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
        "64:ff9b::7f00:1", "2001:db8::1",
    ],
)
def test_non_public_addresses_are_blocked(ip):
    with pytest.raises(BlockedRequestError):
        validate_public_ip(ip, allow_private=False)


@pytest.mark.parametrize("ip", ["93.184.216.34", "1.1.1.1", "2606:4700::1111"])
def test_public_addresses_are_allowed(ip):
    assert str(validate_public_ip(ip, allow_private=False))


def test_metadata_endpoint_is_blocked_by_ip():
    with pytest.raises(BlockedRequestError) as excinfo:
        validate_public_ip("169.254.169.254", allow_private=True)
    assert excinfo.value.reason == "metadata_endpoint"


def test_metadata_hostname_is_blocked():
    with pytest.raises(BlockedRequestError) as excinfo:
        validate_url("https://metadata.google.internal/computeMetadata/v1/")
    assert excinfo.value.reason == "metadata_endpoint"


@pytest.mark.parametrize(
    "url,reason",
    [
        ("file:///etc/passwd", "invalid_url"),
        ("gopher://example.com/", "invalid_url"),
        ("ftp://example.com/x", "invalid_url"),
        ("https://user:pass@example.com/", "invalid_url"),
        ("https://example.com:22/", "port_not_allowed"),
        ("https://example.com:9999/", "port_not_allowed"),
        ("not-a-url", "invalid_url"),
        ("https:///no-host", "invalid_url"),
    ],
)
def test_unacceptable_urls_are_rejected(url, reason):
    with pytest.raises(BlockedRequestError) as excinfo:
        validate_url(url, allow_http=False)
    assert excinfo.value.reason == reason


def test_plain_http_rejected_unless_allowed():
    with pytest.raises(BlockedRequestError) as excinfo:
        validate_url("http://example.com/", allow_http=False)
    assert excinfo.value.reason == "scheme_not_allowed"
    assert validate_url("http://example.com/", allow_http=True)[1] == "example.com"


def test_rebinding_hostname_resolving_to_mixed_addresses_is_rejected(monkeypatch):
    """A host answering with one public and one private address must be refused."""

    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(BlockedRequestError) as excinfo:
        resolve_and_validate("rebind.example", 443, allow_private=False)
    assert excinfo.value.reason == "private_address"


def test_resolution_failure_is_reported_not_swallowed(monkeypatch):
    def fake_getaddrinfo(*args, **kwargs):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(BlockedRequestError) as excinfo:
        resolve_and_validate("nxdomain.example", 443)
    assert excinfo.value.reason == "dns_failure"


def _public_dns(monkeypatch, ip: str = "93.184.216.34") -> None:
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


def test_socket_is_pinned_to_the_validated_address(monkeypatch):
    """The request must be sent to the validated IP with the original Host/SNI."""
    _public_dns(monkeypatch)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["host"] = request.headers.get("host")
        seen["sni"] = request.extensions.get("sni_hostname")
        return httpx.Response(200, text="<html><title>ok</title></html>")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        result = safe_fetch("https://example.test/page", client=client)

    assert result.status_code == 200
    assert seen["url"] == "https://93.184.216.34/page", "socket must target the validated IP"
    assert seen["host"] == "example.test", "Host header must keep the real hostname"
    assert seen["sni"] == "example.test", "TLS SNI must keep the real hostname"


def test_redirect_to_private_address_is_blocked(monkeypatch):
    calls: list[str] = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        calls.append(host)
        ip = "93.184.216.34" if host == "example.test" else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://internal.test/admin"})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        with pytest.raises(BlockedRequestError) as excinfo:
            safe_fetch("https://example.test/start", client=client)
    assert excinfo.value.reason == "private_address"
    assert "internal.test" in calls, "the redirect target must be resolved and re-validated"


def test_redirect_chain_is_bounded(monkeypatch):
    _public_dns(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://example.test/next"})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        with pytest.raises(BlockedRequestError) as excinfo:
            safe_fetch("https://example.test/a", client=client, max_redirects=3)
    assert excinfo.value.reason == "too_many_redirects"


def test_declared_oversized_response_is_refused(monkeypatch):
    _public_dns(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "99999999"}, content=b"x")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        with pytest.raises(ResponseTooLargeError):
            safe_fetch("https://example.test/big", client=client, max_bytes=1000)


def test_undeclared_oversized_body_is_truncated_not_unbounded(monkeypatch):
    _public_dns(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        # A streamed body carries no Content-Length, so the cap must be enforced
        # while reading rather than from the declared header.
        return httpx.Response(200, content=iter([b"a" * 10_000] * 5))

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        result = safe_fetch("https://example.test/big", client=client, max_bytes=4096)
    assert result.truncated is True
    assert len(result.body) == 4096


def test_redirect_chain_is_recorded(monkeypatch):
    _public_dns(monkeypatch)
    hops = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hops["n"] += 1
        if hops["n"] == 1:
            return httpx.Response(301, headers={"location": "https://example.test/final"})
        return httpx.Response(200, text="<html><title>final</title></html>")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        result = safe_fetch("https://example.test/start", client=client)
    assert result.redirect_chain == ["https://example.test/start"]
    assert result.final_url == "https://example.test/final"
