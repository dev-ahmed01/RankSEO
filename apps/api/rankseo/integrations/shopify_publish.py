"""Phase 11.5: approved Shopify SEO changes, with rollback.

Reuses IntegrationConnection (provider="shopify") for the shop's access
token - encrypted at rest, same as every other connection in this
codebase, no new credential-storage mechanism invented.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import ShopifyResourceVersion
from ..security import decrypt_secret
from .shopify import ShopifyAdminClient


@dataclass(slots=True)
class ShopifyPublishResult:
    version: ShopifyResourceVersion
    applied: bool


def apply_seo_change(
    session: Session, *, site_id: str, workspace_id: str, shop: str, access_token_encrypted: str,
    resource_type: str, resource_id: str, title_tag: str | None, description_tag: str | None,
    applied_by_id: str | None = None, client=None,
) -> ShopifyPublishResult:
    token = decrypt_secret(access_token_encrypted)
    if not token:
        raise ValueError("Shopify access token could not be decrypted")

    with ShopifyAdminClient(shop, token, client=client) as admin:
        if resource_type == "product":
            previous = admin.get_product_seo(int(resource_id))
            admin.update_product_seo(int(resource_id), title_tag=title_tag, description_tag=description_tag)
        elif resource_type in ("page", "collection"):
            previous = admin.get_page_seo(int(resource_id))
            admin.update_page_seo(int(resource_id), title_tag=title_tag, description_tag=description_tag)
        else:
            raise ValueError(f"Unsupported Shopify resource_type: {resource_type}")

    version = ShopifyResourceVersion(
        workspace_id=workspace_id, site_id=site_id, resource_type=resource_type, resource_id=str(resource_id),
        previous_title_tag=previous.get("title_tag"), previous_description_tag=previous.get("description_tag"),
        new_title_tag=title_tag, new_description_tag=description_tag, status="applied",
        applied_by_id=applied_by_id, applied_at=utcnow(),
    )
    session.add(version)
    session.flush()
    return ShopifyPublishResult(version=version, applied=True)


def rollback(session: Session, *, version: ShopifyResourceVersion, shop: str, access_token_encrypted: str, client=None) -> None:
    token = decrypt_secret(access_token_encrypted)
    if not token:
        raise ValueError("Shopify access token could not be decrypted")
    with ShopifyAdminClient(shop, token, client=client) as admin:
        if version.resource_type == "product":
            admin.update_product_seo(int(version.resource_id), title_tag=version.previous_title_tag, description_tag=version.previous_description_tag)
        else:
            admin.update_page_seo(int(version.resource_id), title_tag=version.previous_title_tag, description_tag=version.previous_description_tag)
    version.status = "rolled_back"
    version.rolled_back_at = utcnow()
    session.flush()
