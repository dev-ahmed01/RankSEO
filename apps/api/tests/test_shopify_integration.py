"""Phase 11.5: Shopify integration - OAuth HMAC verification, the Admin
API contract (against a mocked transport, not a live store), and
rollback via RankSEO's own stored before-value.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from rankseo.integrations.shopify import (
    ShopifyAdminClient,
    ShopifyError,
    build_install_url,
    verify_callback_hmac,
)
from rankseo.integrations.shopify_publish import apply_seo_change, rollback
from rankseo.models import ShopifyResourceVersion, Site, Workspace
from rankseo.security import encrypt_secret

SHOP = "example-store.myshopify.com"


def _seed_site(session) -> Site:
    unique = uuid.uuid4().hex[:8]
    workspace = Workspace(name="Shopify fixture", slug=f"shopify-{unique}", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(workspace_id=workspace.id, name="Shopify site", origin="https://example-store.com", url_prefix="https://example-store.com/", property_key=f"https://example-store.com/{unique}/", is_verified=True, authorisation_confirmed=True)
    session.add(site)
    session.flush()
    return site


def test_build_install_url_includes_required_scopes():
    url = build_install_url(SHOP, state="abc123")
    assert SHOP in url
    assert "write_products" in url
    assert "state=abc123" in url


def test_callback_hmac_verification_rejects_tampered_params(monkeypatch):
    import rankseo.integrations.shopify as shopify_module
    monkeypatch.setattr(shopify_module, "get_settings", lambda: type("S", (), {"shopify_client_secret": "test-secret"})())

    import hashlib
    import hmac as hmac_module
    params = {"shop": SHOP, "timestamp": "1700000000", "code": "abc"}
    message = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    valid_hmac = hmac_module.new(b"test-secret", message.encode(), hashlib.sha256).hexdigest()

    assert verify_callback_hmac({**params, "hmac": valid_hmac}) is True
    assert verify_callback_hmac({**params, "hmac": "0" * 64}) is False
    tampered = {**params, "code": "tampered"}
    assert verify_callback_hmac({**tampered, "hmac": valid_hmac}) is False


def _mock_client(product_state: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/products/123.json"):
            return httpx.Response(200, json={"product": {"id": 123, **product_state}})
        if request.method == "PUT" and request.url.path.endswith("/products/123.json"):
            import json
            body = json.loads(request.content)
            product_state.update({k: v for k, v in body["product"].items() if k != "id"})
            return httpx.Response(200, json={"product": {"id": 123, **product_state}})
        return httpx.Response(404, json={"errors": "Not Found"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_product_seo_update_contract():
    state = {"metafields_global_title_tag": "Old Title", "metafields_global_description_tag": "Old description"}
    with _mock_client(state) as client:
        admin = ShopifyAdminClient(SHOP, "test-token", client=client)
        before = admin.get_product_seo(123)
        assert before["title_tag"] == "Old Title"
        admin.update_product_seo(123, title_tag="New Title", description_tag="New description")
        after = admin.get_product_seo(123)
        assert after["title_tag"] == "New Title"
        assert after["description_tag"] == "New description"


def test_admin_client_raises_on_unauthenticated():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"errors": "Invalid API key"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        admin = ShopifyAdminClient(SHOP, "bad-token", client=client)
        with pytest.raises(ShopifyError) as exc_info:
            admin.get_product_seo(123)
        assert exc_info.value.code == "unauthenticated"


def test_apply_and_rollback_records_version_history(session):
    site = _seed_site(session)
    state = {"metafields_global_title_tag": "Original Title", "metafields_global_description_tag": "Original description"}
    encrypted_token = encrypt_secret("test-token")

    with _mock_client(state) as client:
        result = apply_seo_change(
            session, site_id=site.id, workspace_id=site.workspace_id, shop=SHOP, access_token_encrypted=encrypted_token,
            resource_type="product", resource_id="123", title_tag="Optimised Title", description_tag="Optimised description",
            client=client,
        )
    assert result.applied is True
    assert result.version.previous_title_tag == "Original Title"
    assert result.version.new_title_tag == "Optimised Title"
    assert state["metafields_global_title_tag"] == "Optimised Title"

    with _mock_client(state) as client:
        rollback(session, version=result.version, shop=SHOP, access_token_encrypted=encrypted_token, client=client)
    assert state["metafields_global_title_tag"] == "Original Title"
    assert result.version.status == "rolled_back"


def test_version_history_tenant_scoped(session):
    site_a = _seed_site(session)
    site_b = _seed_site(session)
    session.add(ShopifyResourceVersion(workspace_id=site_a.workspace_id, site_id=site_a.id, resource_type="product", resource_id="1", status="applied"))
    session.flush()
    from sqlalchemy import select
    rows = list(session.execute(select(ShopifyResourceVersion).where(ShopifyResourceVersion.site_id == site_b.id)).scalars())
    assert rows == []
