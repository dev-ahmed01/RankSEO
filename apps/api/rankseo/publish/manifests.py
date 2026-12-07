"""Manifest construction.

A manifest is the **full current desired state** of every page override for
one site, not a diff — so a connector that was offline for any length of
time, or a freshly-installed one, converges to the correct state from a
single fetch rather than needing to replay a change log. It is versioned
with one monotonically-increasing integer per site
(``ConnectorInstallation.current_manifest_version``): every publish or
rollback increments it, and the connector refuses to apply a manifest whose
version is not strictly greater than the last one it applied (replay
protection — see ``docs/PUBLISHING_SECURITY.md`` and the TypeScript SDK's
own check, which enforces the identical rule independently).

Only structured, validated fields are ever included: a URL, a title, a
description. There is no field through which arbitrary HTML, a script, or a
remote code reference could travel — the schema itself makes that
impossible, not just a validation rule that could be bypassed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import VERSION_ROLLED_BACK, ConnectorInstallation, MetadataVersion
from . import signing

MANIFEST_SCHEMA_VERSION = 1


@dataclass(slots=True)
class ManifestEntry:
    url: str
    title: str
    description: str

    def as_dict(self) -> dict[str, str]:
        return {"url": self.url, "title": self.title, "description": self.description}


@dataclass(slots=True)
class Manifest:
    schema_version: int
    site_id: str
    version: int
    issued_at: str
    entries: list[ManifestEntry] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "site_id": self.site_id,
            "version": self.version,
            "issued_at": self.issued_at,
            "entries": [e.as_dict() for e in sorted(self.entries, key=lambda e: e.url)],
        }


def canonical_bytes(payload: dict[str, Any]) -> bytes:
    """Deterministic serialisation: sorted keys, no insignificant whitespace,
    so signing and verification always operate on identical bytes regardless
    of dict insertion order or JSON library formatting differences."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def current_active_entries(session: Session, site_id: str) -> list[ManifestEntry]:
    """For each page, the most recent version that is *not itself* rolled
    back — skipping over rolled-back rows rather than merely filtering the
    latest one. This is what makes "restore the previous approved version"
    work by marking only the newest row rolled back: the next-newest
    still-active row for that page automatically becomes current again. A
    page with no remaining active row at all is simply absent from the
    manifest, so the connector's own documented fallback restores the site's
    native metadata for it — RankSEO never has to reconstruct or guess what
    that native text was."""
    rows = session.execute(
        select(MetadataVersion)
        .where(MetadataVersion.site_id == site_id)
        .order_by(MetadataVersion.page_id, MetadataVersion.version_number.desc())
    ).scalars()
    active_by_page: dict[str, MetadataVersion] = {}
    seen_pages: set[str] = set()
    for row in rows:
        if row.page_id in seen_pages:
            continue
        if row.state == VERSION_ROLLED_BACK:
            continue
        active_by_page[row.page_id] = row
        seen_pages.add(row.page_id)
    return [
        ManifestEntry(url=row.page_url, title=row.published_title, description=row.published_description)
        for row in active_by_page.values()
    ]


def build_manifest(session: Session, *, installation: ConnectorInstallation) -> Manifest:
    entries = current_active_entries(session, installation.site_id)
    return Manifest(
        schema_version=MANIFEST_SCHEMA_VERSION,
        site_id=installation.site_id,
        version=installation.current_manifest_version,
        issued_at=datetime.now(timezone.utc).isoformat(),
        entries=entries,
    )


def sign_manifest(installation: ConnectorInstallation, manifest: Manifest) -> tuple[dict[str, Any], str]:
    payload = manifest.as_dict()
    signature = signing.sign(installation.signing_private_key_encrypted, canonical_bytes(payload))
    return payload, signature


def verify_manifest(public_key_b64: str, payload: dict[str, Any], signature_b64: str) -> bool:
    return signing.verify(public_key_b64, canonical_bytes(payload), signature_b64)
