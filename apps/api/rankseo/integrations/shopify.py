"""Phase 11.5: Shopify integration.

Shopify apps use a genuinely different model than Phase 5's pull-based
manifest protocol: a merchant installs the app via Shopify's own OAuth
flow, and the app then PUSHES approved changes through Shopify's
documented Admin REST API using the resulting access token. This is a
deliberate, documented exception to the "strict pull" design (see
docs/SHOPIFY_INTEGRATION.md) - Shopify's own platform does not support
a merchant's theme polling an external manifest the way a self-hosted
Next.js/WordPress site can.

NOT LIVE-VERIFIED. No real Shopify Partner account or development
store exists in this environment - everything here is implemented and
contract-tested against Shopify's documented, versioned REST Admin API
shape, exactly the same honesty standard already applied to GSC/GA4.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from ..config import get_settings

SHOPIFY_API_VERSION = "2024-01"
REQUIRED_SCOPES = "read_products,write_products,read_content,write_content"

# Every real Shopify store's Admin API/OAuth host is exactly
# "<handle>.myshopify.com" - Shopify's own documented domain shape.
# `shop` reaches this module from a merchant-entered value (today, only
# via the test fixture; no API route calls these functions yet - see
# docs/SHOPIFY_INTEGRATION.md). It is interpolated directly into the
# HOST of every request this module makes, including exchange_code's
# POST of this app's own client_secret - an unvalidated `shop` would let
# a caller redirect that secret, and later a real access token, to an
# arbitrary attacker-controlled host. Validated here, once, at the
# lowest layer, so every current and future caller gets this for free
# rather than depending on each call site remembering to check it.
_SHOP_DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")


def _validate_shop_domain(shop: str) -> str:
    if not _SHOP_DOMAIN_RE.match(shop.lower()):
        raise ShopifyError(f"Invalid Shopify shop domain: {shop!r}", code="invalid_shop_domain")
    return shop


class ShopifyError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str = "shopify_error") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(slots=True)
class ShopifyTokenBundle:
    access_token: str
    scope: str


def build_install_url(shop: str, *, state: str) -> str:
    shop = _validate_shop_domain(shop)
    settings = get_settings()
    params = {
        "client_id": settings.shopify_client_id,
        "scope": REQUIRED_SCOPES,
        "redirect_uri": settings.shopify_redirect_uri,
        "state": state,
    }
    return f"https://{shop}/admin/oauth/authorize?{urlencode(params)}"


def verify_callback_hmac(query_params: dict[str, str]) -> bool:
    """Shopify signs every OAuth callback and webhook with an HMAC over
    the sorted query string, using the app's client secret - this is
    Shopify's own documented authenticity check, not invented here."""
    settings = get_settings()
    received = query_params.get("hmac", "")
    if not received:
        return False
    message = "&".join(f"{k}={v}" for k, v in sorted(query_params.items()) if k != "hmac")
    expected = hmac.new(settings.shopify_client_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received)


def exchange_code(shop: str, code: str, *, client: httpx.Client | None = None) -> ShopifyTokenBundle:
    shop = _validate_shop_domain(shop)
    settings = get_settings()
    owns = client is None
    http = client or httpx.Client(timeout=20.0, trust_env=False)
    try:
        response = http.post(
            f"https://{shop}/admin/oauth/access_token",
            json={"client_id": settings.shopify_client_id, "client_secret": settings.shopify_client_secret, "code": code},
        )
    except httpx.HTTPError as exc:
        raise ShopifyError(f"Could not reach Shopify: {type(exc).__name__}", code="network") from exc
    finally:
        if owns:
            http.close()
    if response.status_code >= 400:
        raise ShopifyError(f"Shopify token exchange returned {response.status_code}", status=response.status_code, code="token_error")
    payload = response.json()
    if "access_token" not in payload:
        raise ShopifyError("Shopify response contained no access token", code="token_error")
    return ShopifyTokenBundle(access_token=payload["access_token"], scope=payload.get("scope", ""))


class ShopifyAdminClient:
    """Read-only-by-default wrapper; every write method is explicit and
    named for exactly what it changes - never a generic 'update resource'
    call that could be pointed at an unapproved field."""

    def __init__(self, shop: str, access_token: str, *, client: httpx.Client | None = None) -> None:
        shop = _validate_shop_domain(shop)
        self._base = f"https://{shop}/admin/api/{SHOPIFY_API_VERSION}"
        self._token = access_token
        self._owns_client = client is None
        self._http = client or httpx.Client(timeout=30.0, trust_env=False)

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> ShopifyAdminClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {"X-Shopify-Access-Token": self._token, "Content-Type": "application/json", "Accept": "application/json"}

    def _request(self, method: str, path: str, *, json_body: dict | None = None) -> dict:
        response = self._http.request(method, f"{self._base}{path}", headers=self._headers(), json=json_body)
        if response.status_code == 401:
            raise ShopifyError("Shopify rejected the access token", status=401, code="unauthenticated")
        if response.status_code == 404:
            raise ShopifyError("Shopify resource not found", status=404, code="not_found")
        if response.status_code == 429:
            raise ShopifyError("Shopify rate limit exceeded", status=429, code="rate_limited")
        if response.status_code >= 400:
            raise ShopifyError(f"Shopify returned {response.status_code}", status=response.status_code)
        return response.json() or {}

    def get_product_seo(self, product_id: int) -> dict:
        payload = self._request("GET", f"/products/{product_id}.json")
        product = payload.get("product", {})
        return {
            "title_tag": product.get("metafields_global_title_tag"),
            "description_tag": product.get("metafields_global_description_tag"),
        }

    def update_product_seo(self, product_id: int, *, title_tag: str | None = None, description_tag: str | None = None) -> dict:
        """Only the two documented global SEO metafields - never an
        arbitrary field, never product content itself."""
        body: dict = {"product": {"id": product_id}}
        if title_tag is not None:
            body["product"]["metafields_global_title_tag"] = title_tag
        if description_tag is not None:
            body["product"]["metafields_global_description_tag"] = description_tag
        return self._request("PUT", f"/products/{product_id}.json", json_body=body)

    def get_page_seo(self, page_id: int) -> dict:
        payload = self._request("GET", f"/pages/{page_id}.json")
        page = payload.get("page", {})
        return {"title_tag": page.get("metafields_global_title_tag"), "description_tag": page.get("metafields_global_description_tag")}

    def update_page_seo(self, page_id: int, *, title_tag: str | None = None, description_tag: str | None = None) -> dict:
        body: dict = {"page": {"id": page_id}}
        if title_tag is not None:
            body["page"]["metafields_global_title_tag"] = title_tag
        if description_tag is not None:
            body["page"]["metafields_global_description_tag"] = description_tag
        return self._request("PUT", f"/pages/{page_id}.json", json_body=body)
