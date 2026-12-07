"""Tests for the Phase 5 embedded website optimisation connector: signing,
manifest construction, the policy engine, publish/rollback orchestration,
deployment verification, and the full connector-facing HTTP contract
(authentication, scoping, cross-tenant isolation).

Every test in this file gets a freshly wiped database (the ``session``/
``clean_db`` fixtures from conftest.py), so service-level and API-level tests
can be freely interleaved without the module-scope-ordering trick
test_optimisation_engine.py uses for its own, separately-seeded fixture.
"""

from __future__ import annotations

import socket
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from rankseo.db import utcnow
from rankseo.models import (
    CANDIDATE_SELECTED,
    RECOMMENDATION_APPROVED,
    VERSION_PUBLISHED,
    VERSION_ROLLED_BACK,
    VERSION_VERIFIED,
    ConnectorCredential,
    ConnectorInstallation,
    DeploymentManifest,
    MetadataCandidate,
    MetadataVersion,
    OptimisationRecommendation,
    Page,
    PublishingPolicy,
    Site,
    Workspace,
)
from rankseo.optimisation.recommendations import apply_transition
from rankseo.publish import deployment, manifests
from rankseo.publish.policy import default_policy_for, evaluate_policy
from rankseo.publish.signing import issue_keypair, sign, verify
from rankseo.publish.verification import verify_deployment
from rankseo.security import hash_token

from .conftest import make_member, register_site

PUB_ORIGIN = "https://pub-fixture.rankseo.test"


# --------------------------------------------------------------- DB helpers
def _seed_site(session) -> Site:
    workspace = Workspace(name="Publishing fixture", slug="publishing-fixture", kind="live")
    session.add(workspace)
    session.flush()
    site = Site(
        workspace_id=workspace.id, name="Publishing fixture site", origin=PUB_ORIGIN,
        url_prefix=f"{PUB_ORIGIN}/", property_key=f"{PUB_ORIGIN}/", is_verified=True, authorisation_confirmed=True,
    )
    session.add(site)
    session.flush()
    return site


def _seed_installation(session, site: Site) -> ConnectorInstallation:
    keypair = issue_keypair()
    installation = ConnectorInstallation(
        workspace_id=site.workspace_id, site_id=site.id, signing_public_key=keypair.public_key_b64,
        signing_private_key_encrypted=keypair.private_key_encrypted, status="connected",
    )
    session.add(installation)
    session.flush()
    return installation


def _seed_policy(session, site: Site, **overrides) -> PublishingPolicy:
    policy = default_policy_for(site.id, site.workspace_id)
    for key, value in overrides.items():
        setattr(policy, key, value)
    session.add(policy)
    session.flush()
    return policy


def _seed_page(session, site: Site, *, path: str = "/rooms", title: str = "Old title", description: str = "Old description.") -> Page:
    page = Page(
        workspace_id=site.workspace_id, site_id=site.id, url=f"{PUB_ORIGIN}{path}", url_path=path,
        title=title, meta_description=description,
    )
    session.add(page)
    session.flush()
    return page


def _seed_candidate(session, site: Site, page: Page, *, title: str, description: str, score: float = 90.0, confidence: str = "high") -> MetadataCandidate:
    candidate = MetadataCandidate(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, strategy="primary_keyword_alignment",
        title=title, description=description, score=score, confidence=confidence, hard_failures=[], warnings=[],
        status=CANDIDATE_SELECTED, content_fingerprint="fingerprint",
    )
    session.add(candidate)
    session.flush()
    return candidate


def _seed_recommendation(session, site: Site, page: Page, candidate: MetadataCandidate) -> OptimisationRecommendation:
    recommendation = OptimisationRecommendation(
        workspace_id=site.workspace_id, site_id=site.id, page_id=page.id, selected_candidate_id=candidate.id,
        status=RECOMMENDATION_APPROVED, quality_score=candidate.score,
    )
    session.add(recommendation)
    session.flush()
    return recommendation


def _publish_ready(session) -> dict:
    """A site with a connector, a monitor-only-by-default policy overridden
    to approval_required (and a generous quality floor), and one
    page/candidate/recommendation already approved and ready to schedule."""
    site = _seed_site(session)
    installation = _seed_installation(session, site)
    policy = _seed_policy(session, site, mode="approval_required", min_quality_score=50.0, min_evidence_confidence="low")
    page = _seed_page(session, site)
    candidate = _seed_candidate(
        session, site, page, title="Great Value Student Rooms in Manchester",
        description="Book verified student accommodation in Manchester with flexible terms.",
    )
    recommendation = _seed_recommendation(session, site, page, candidate)
    session.commit()
    return {
        "site": site, "installation": installation, "policy": policy, "page": page,
        "candidate": candidate, "recommendation": recommendation,
    }


# =========================================================== signing/manifest
def test_signing_roundtrip_and_tamper_detection():
    keypair = issue_keypair()
    message = b"the manifest bytes"
    signature = sign(keypair.private_key_encrypted, message)
    assert verify(keypair.public_key_b64, message, signature) is True
    assert verify(keypair.public_key_b64, b"different bytes", signature) is False
    other = issue_keypair()
    assert verify(other.public_key_b64, message, signature) is False


def test_canonical_bytes_is_order_independent():
    a = manifests.canonical_bytes({"b": 2, "a": 1})
    b = manifests.canonical_bytes({"a": 1, "b": 2})
    assert a == b


def test_manifest_is_a_full_snapshot_of_every_active_page(session):
    data = _publish_ready(session)
    site, installation, policy = data["site"], data["installation"], data["policy"]
    second_page = _seed_page(session, site, path="/pricing", title="Pricing", description="Pricing page.")
    second_candidate = _seed_candidate(session, site, second_page, title="Transparent Student Housing Pricing", description="See our verified student housing prices and terms.")
    second_recommendation = _seed_recommendation(session, site, second_page, second_candidate)
    session.commit()
    apply_transition(session, data["recommendation"], "scheduled")
    apply_transition(session, second_recommendation, "scheduled")
    session.commit()

    deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=installation, policy=policy)
    deployment.publish_recommendation(session, recommendation=second_recommendation, installation=installation, policy=policy)
    session.commit()

    manifest = manifests.build_manifest(session, installation=installation)
    urls = {e.url for e in manifest.entries}
    assert urls == {data["page"].url, second_page.url}
    assert manifest.version == installation.current_manifest_version == 2


# =========================================================== policy engine
def test_monitor_only_is_the_default_and_blocks_publishing(session):
    site = _seed_site(session)
    installation = _seed_installation(session, site)
    policy = default_policy_for(site.id, site.workspace_id)  # never overridden: monitor_only
    session.add(policy)
    page = _seed_page(session, site)
    candidate = _seed_candidate(session, site, page, title="Great Value Student Rooms", description="Book now.")
    recommendation = _seed_recommendation(session, site, page, candidate)
    session.commit()
    apply_transition(session, recommendation, "scheduled")
    session.commit()

    with pytest.raises(deployment.PolicyDeniedError, match="Monitor Only"):
        deployment.publish_recommendation(session, recommendation=recommendation, installation=installation, policy=policy)
    assert recommendation.status == "scheduled"  # a denial never silently advances the recommendation


def test_protected_path_is_never_published_even_with_a_perfect_score(session):
    data = _publish_ready(session)
    login_page = _seed_page(session, data["site"], path="/login", title="Sign in", description="Sign in to your account.")
    candidate = _seed_candidate(session, data["site"], login_page, title="Perfect Score Candidate", description="A flawless, highly relevant description.", score=100.0)
    recommendation = _seed_recommendation(session, data["site"], login_page, candidate)
    session.commit()
    apply_transition(session, recommendation, "scheduled")
    session.commit()

    decision = evaluate_policy(
        session, policy=data["policy"], installation=data["installation"], recommendation=recommendation,
        candidate=candidate, page=login_page,
    )
    assert decision.allowed is False
    assert any("protected" in reason for reason in decision.reasons)


def test_quality_threshold_blocks_a_low_scoring_candidate(session):
    data = _publish_ready(session)
    low_candidate = _seed_candidate(session, data["site"], data["page"], title="Low score", description="Low score description.", score=10.0)
    recommendation = _seed_recommendation(session, data["site"], data["page"], low_candidate)
    session.commit()
    decision = evaluate_policy(
        session, policy=data["policy"], installation=data["installation"], recommendation=recommendation,
        candidate=low_candidate, page=data["page"],
    )
    assert decision.allowed is False
    assert any("Quality score" in reason for reason in decision.reasons)


def test_emergency_freeze_blocks_publishing_regardless_of_mode(session):
    data = _publish_ready(session)
    data["installation"].emergency_freeze = True
    session.commit()
    decision = evaluate_policy(
        session, policy=data["policy"], installation=data["installation"], recommendation=data["recommendation"],
        candidate=data["candidate"], page=data["page"],
    )
    assert decision.allowed is False
    assert any("freeze" in reason.lower() for reason in decision.reasons)


def test_rate_limit_max_changes_per_period_blocks_further_publishing(session):
    data = _publish_ready(session)
    data["policy"].max_changes_per_period = 1
    session.commit()
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    second_page = _seed_page(session, data["site"], path="/pricing")
    second_candidate = _seed_candidate(session, data["site"], second_page, title="Second Candidate Title Here", description="Second candidate description text.")
    second_recommendation = _seed_recommendation(session, data["site"], second_page, second_candidate)
    session.commit()
    apply_transition(session, second_recommendation, "scheduled")
    session.commit()

    with pytest.raises(deployment.PolicyDeniedError, match="maximum of 1"):
        deployment.publish_recommendation(session, recommendation=second_recommendation, installation=data["installation"], policy=data["policy"])


def test_min_interval_blocks_a_second_change_to_the_same_page_too_soon(session):
    data = _publish_ready(session)
    data["policy"].max_changes_per_period = 100
    session.commit()
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    second_candidate = _seed_candidate(session, data["site"], data["page"], title="A Different Later Title", description="A different later description.")
    second_recommendation = _seed_recommendation(session, data["site"], data["page"], second_candidate)
    session.commit()
    apply_transition(session, second_recommendation, "scheduled")
    session.commit()

    with pytest.raises(deployment.PolicyDeniedError, match="minimum.*interval"):
        deployment.publish_recommendation(session, recommendation=second_recommendation, installation=data["installation"], policy=data["policy"])


# =========================================================== publish/rollback
def test_publish_happy_path_signs_and_persists_a_manifest(session):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()

    outcome = deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    assert outcome.metadata_version.state == VERSION_PUBLISHED
    assert outcome.metadata_version.published_title == data["candidate"].title
    assert outcome.manifest_version == 1
    assert data["recommendation"].status == "published"

    manifest_row = session.execute(select(DeploymentManifest).where(DeploymentManifest.site_id == data["site"].id)).scalar_one()
    assert manifests.verify_manifest(data["installation"].signing_public_key, manifest_row.payload, manifest_row.signature) is True
    tampered = dict(manifest_row.payload)
    tampered["entries"] = []
    assert manifests.verify_manifest(data["installation"].signing_public_key, tampered, manifest_row.signature) is False


def test_rollback_with_no_prior_version_restores_native_metadata(session):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    result = deployment.rollback_page(session, site=data["site"], installation=data["installation"], page_id=data["page"].id, reason="test rollback")
    session.commit()

    assert result["restored_native"] is True
    assert result["manifest_version"] == 2
    manifest = manifests.build_manifest(session, installation=data["installation"])
    assert data["page"].url not in {e.url for e in manifest.entries}
    version = session.get(MetadataVersion, data["recommendation"].deployment_version_id)
    assert version.state == VERSION_ROLLED_BACK


def test_rollback_with_a_prior_version_restores_it_instead_of_native(session):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    second_candidate = _seed_candidate(session, data["site"], data["page"], title="A Newer Candidate Title", description="A newer candidate description text here.")
    second_recommendation = _seed_recommendation(session, data["site"], data["page"], second_candidate)
    session.commit()
    data["policy"].min_interval_days_between_changes = 0
    session.commit()
    apply_transition(session, second_recommendation, "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=second_recommendation, installation=data["installation"], policy=data["policy"])
    session.commit()

    result = deployment.rollback_page(session, site=data["site"], installation=data["installation"], page_id=data["page"].id)
    session.commit()

    assert result["restored_native"] is False
    manifest = manifests.build_manifest(session, installation=data["installation"])
    active = next(e for e in manifest.entries if e.url == data["page"].url)
    assert active.title == data["candidate"].title  # the FIRST candidate's title, restored


def test_disable_overrides_rolls_back_every_page_and_disables_the_connector(session):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    rolled_back = deployment.disable_overrides(session, installation=data["installation"])
    session.commit()

    assert rolled_back == 1
    assert data["installation"].status == "disabled"
    assert data["installation"].publishing_enabled is False
    manifest = manifests.build_manifest(session, installation=data["installation"])
    assert manifest.entries == []


# =========================================================== deployment verification
@pytest.fixture()
def resolvable_dns(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "pub-fixture.rankseo.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        raise socket.gaierror(f"unexpected host {host}")

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


def _mock_http_client(html: str, *, status_code: int = 200) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text=html, headers={"content-type": "text/html; charset=utf-8"})

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_verification_passes_when_live_html_matches_the_published_metadata(session, resolvable_dns):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    outcome = deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    html = f"<html><head><title>{data['candidate'].title}</title><meta name='description' content='{data['candidate'].description}'></head><body>ok</body></html>"
    with _mock_http_client(html) as http_client:
        result = verify_deployment(session, metadata_version=outcome.metadata_version, http_client=http_client)
    session.commit()

    assert result.passed is True
    assert outcome.metadata_version.state == VERSION_VERIFIED
    assert outcome.metadata_version.verified_at is not None


def test_verification_fails_when_live_html_does_not_match(session, resolvable_dns):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    outcome = deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    html = "<html><head><title>Something else entirely</title></head><body>ok</body></html>"
    with _mock_http_client(html) as http_client:
        result = verify_deployment(session, metadata_version=outcome.metadata_version, http_client=http_client)

    assert result.passed is False
    assert "title_mismatch" in result.issues
    assert outcome.metadata_version.state == VERSION_PUBLISHED  # never marked verified on a mismatch


def test_verification_detects_duplicate_title_tags(session, resolvable_dns):
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    outcome = deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    html = f"<html><head><title>{data['candidate'].title}</title><title>Duplicate</title></head><body>ok</body></html>"
    with _mock_http_client(html) as http_client:
        result = verify_deployment(session, metadata_version=outcome.metadata_version, http_client=http_client)

    assert result.duplicate_or_conflicting is True
    assert result.passed is False


def test_verification_handles_the_site_being_offline_without_crashing(session, resolvable_dns):
    """Simulates RankSEO being unable to reach the site (e.g. the connector,
    or the site itself, is offline) — the check must record a clean result,
    never raise, and the site's own serving behaviour is of course
    unaffected since nothing here is in that request path."""
    data = _publish_ready(session)
    apply_transition(session, data["recommendation"], "scheduled")
    session.commit()
    outcome = deployment.publish_recommendation(session, recommendation=data["recommendation"], installation=data["installation"], policy=data["policy"])
    session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        result = verify_deployment(session, metadata_version=outcome.metadata_version, http_client=http_client)

    assert result.passed is False
    assert result.error is not None
    assert outcome.metadata_version.state == VERSION_PUBLISHED


# =========================================================== API: admin surface
@pytest.fixture()
def pub_site(owner):
    response = owner.post("/api/v1/workspaces", json={"name": "Publishing API fixture", "kind": "demo"})
    assert response.status_code == 201
    workspace_id = response.json()["id"]
    site = register_site(owner, workspace_id, name="Publishing API site", url_prefix="https://pub-api.rankseo.test/")
    return workspace_id, site["id"]


def test_install_connector_returns_a_public_key_and_never_a_private_one(owner, pub_site):
    _workspace_id, site_id = pub_site
    response = owner.post(f"/api/v1/sites/{site_id}/connector/install", json={"framework": "nextjs"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["signing_public_key"]
    assert "signing_private_key_encrypted" not in body
    assert "private" not in str(body).lower()


def test_installing_twice_is_refused(owner, pub_site):
    _workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    response = owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    assert response.status_code == 409


def test_viewer_cannot_install_a_connector_or_create_credentials(owner, pub_site):
    workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    viewer = make_member(owner, workspace_id, "pub-viewer@example.test", "viewer", "ViewerPass!2026x")
    assert viewer.post(f"/api/v1/sites/{site_id}/connector/install", json={}).status_code in (403, 409)
    assert viewer.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "x", "scopes": ["manifest_read"]}).status_code == 403


def test_editor_cannot_install_a_connector_only_owner_can(owner, pub_site):
    workspace_id, site_id = pub_site
    editor = make_member(owner, workspace_id, "pub-editor@example.test", "editor", "EditorPass!2026x")
    response = editor.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    assert response.status_code == 403


def test_credential_token_is_shown_once_and_never_again(owner, pub_site):
    _workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    created = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Primary", "scopes": ["manifest_read"]})
    assert created.status_code == 201
    token = created.json()["token"]
    assert token.startswith("rsk_") or len(token) > 20

    listing = owner.get(f"/api/v1/sites/{site_id}/connector/credentials")
    assert listing.status_code == 200
    assert all("token" not in row for row in listing.json())
    assert listing.json()[0]["token_prefix"] == token[:12]


def test_revoked_credential_can_no_longer_be_used(owner, pub_site):
    _workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    created = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Primary", "scopes": ["manifest_read"]})
    token, credential_id = created.json()["token"], created.json()["credential"]["id"]

    owner.post(f"/api/v1/sites/{site_id}/connector/credentials/{credential_id}/revoke", json={})
    response = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_expired_credential_is_refused(owner, pub_site, session):
    _workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    created = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Primary", "scopes": ["manifest_read"]})
    token = created.json()["token"]

    row = session.execute(select(ConnectorCredential).where(ConnectorCredential.token_hash == hash_token(token))).scalar_one()
    row.expires_at = utcnow() - timedelta(days=1)
    session.commit()

    response = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


# =========================================================== API: connector surface
def test_manifest_fetch_requires_a_bearer_token(owner, pub_site):
    response = owner.client.get("/api/v1/connector/manifest")
    assert response.status_code == 401


def test_manifest_fetch_rejects_a_credential_without_the_right_scope(owner, pub_site):
    _workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    created = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Heartbeat only", "scopes": ["heartbeat_write"]})
    token = created.json()["token"]
    response = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_manifest_fetch_succeeds_with_a_valid_scoped_credential(owner, pub_site):
    _workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    created = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Reader", "scopes": ["manifest_read"]})
    token = created.json()["token"]
    response = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    body = response.json()
    assert "payload" in body and "signature" in body
    assert body["payload"]["entries"] == []  # nothing published yet, but still a validly signed manifest


def test_a_malformed_bearer_token_is_rejected(owner, pub_site):
    response = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": "Bearer not-a-real-token"})
    assert response.status_code == 401


def test_cross_tenant_credential_can_only_ever_see_its_own_site(owner, workspace_a):
    """The structural guarantee: the connector endpoints take no site_id at
    all, so a credential issued for site A can never be pointed at site B —
    there is no parameter through which to even try."""
    user_b = make_member(owner, workspace_a, "pub-b-owner@example.test", "viewer", "PubBOwner!2026x")
    response = user_b.post("/api/v1/workspaces", json={"name": "Tenant B Publishing", "kind": "live"})
    workspace_b = response.json()["id"]
    members = owner.get(f"/api/v1/workspaces/{workspace_a}/members").json()
    membership = next(m for m in members if m["user_email"] == "pub-b-owner@example.test")
    owner.delete(f"/api/v1/workspaces/{workspace_a}/members/{membership['id']}")
    user_b.login()

    site_a = register_site(owner, workspace_a, name="Site A Pub", url_prefix="https://tenant-a-pub.test/")
    site_b = register_site(user_b, workspace_b, name="Site B Pub", url_prefix="https://tenant-b-pub.test/")

    owner.post(f"/api/v1/sites/{site_a['id']}/connector/install", json={})
    user_b.post(f"/api/v1/sites/{site_b['id']}/connector/install", json={})
    token_a = owner.post(f"/api/v1/sites/{site_a['id']}/connector/credentials", json={"label": "A", "scopes": ["manifest_read"]}).json()["token"]
    token_b = user_b.post(f"/api/v1/sites/{site_b['id']}/connector/credentials", json={"label": "B", "scopes": ["manifest_read"]}).json()["token"]

    manifest_a = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {token_a}"}).json()
    manifest_b = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {token_b}"}).json()
    assert manifest_a["payload"]["site_id"] == site_a["id"]
    assert manifest_b["payload"]["site_id"] == site_b["id"]
    assert manifest_a["payload"]["site_id"] != manifest_b["payload"]["site_id"]


def test_heartbeat_and_ack_update_the_installation_and_version_state(owner, pub_site, session):
    workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    reader = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Reader", "scopes": ["manifest_read", "heartbeat_write", "ack_write"]}).json()["token"]

    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    installation = session.execute(select(ConnectorInstallation).where(ConnectorInstallation.site_id == site_id)).scalar_one()
    policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == site_id)).scalar_one()
    policy.mode = "approval_required"
    policy.min_quality_score = 0.0
    policy.min_evidence_confidence = "low"
    page = _seed_page(session, site, path="/rooms")
    candidate = _seed_candidate(session, site, page, title="A Candidate Title For Ack Test", description="A description for the ack test.")
    recommendation = _seed_recommendation(session, site, page, candidate)
    session.commit()
    apply_transition(session, recommendation, "scheduled")
    session.commit()
    deployment.publish_recommendation(session, recommendation=recommendation, installation=installation, policy=policy)
    session.commit()

    heartbeat = owner.client.post("/api/v1/connector/heartbeat", json={"sdk_version": "0.1.0"}, headers={"Authorization": f"Bearer {reader}"})
    assert heartbeat.status_code == 200

    ack = owner.client.post("/api/v1/connector/ack", json={"version_number": 1, "applied": True}, headers={"Authorization": f"Bearer {reader}"})
    assert ack.status_code == 200
    assert ack.json()["caught_up"] is True

    session.refresh(session.get(MetadataVersion, recommendation.deployment_version_id))
    version = session.get(MetadataVersion, recommendation.deployment_version_id)
    assert version.state == "acknowledged"


def test_publish_endpoint_full_journey_approve_to_rollback(owner, pub_site, session):
    workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    owner.put(f"/api/v1/sites/{site_id}/publishing/policy", json={"mode": "approval_required", "min_quality_score": 0, "min_evidence_confidence": "low"})

    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    page = _seed_page(session, site, path="/rooms")
    candidate = _seed_candidate(session, site, page, title="Full Journey Candidate Title", description="Full journey candidate description text.")
    recommendation = _seed_recommendation(session, site, page, candidate)
    session.commit()

    response = owner.post(f"/api/v1/sites/{site_id}/publishing/publish", json={"recommendation_id": recommendation.id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["policy_allowed"] is True
    assert body["manifest_version"] == 1

    reader_token = owner.post(f"/api/v1/sites/{site_id}/connector/credentials", json={"label": "Reader", "scopes": ["manifest_read"]}).json()["token"]
    manifest_response = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {reader_token}"})
    assert manifest_response.status_code == 200
    entries = manifest_response.json()["payload"]["entries"]
    assert any(e["url"] == page.url and e["title"] == candidate.title for e in entries)

    rollback_response = owner.post(f"/api/v1/sites/{site_id}/publishing/rollback", json={"page_id": page.id, "reason": "test"})
    assert rollback_response.status_code == 200
    assert rollback_response.json()["restored_native"] is True

    manifest_after_rollback = owner.client.get("/api/v1/connector/manifest", headers={"Authorization": f"Bearer {reader_token}"}).json()
    assert manifest_after_rollback["payload"]["entries"] == []


def test_publish_endpoint_requires_editor_role(owner, pub_site, session):
    workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    page = _seed_page(session, site)
    candidate = _seed_candidate(session, site, page, title="Role Check Candidate", description="Role check description.")
    recommendation = _seed_recommendation(session, site, page, candidate)
    session.commit()

    viewer = make_member(owner, workspace_id, "pub-role-viewer@example.test", "viewer", "RoleView!2026x")
    response = viewer.post(f"/api/v1/sites/{site_id}/publishing/publish", json={"recommendation_id": recommendation.id})
    assert response.status_code == 403


def test_publish_endpoint_refuses_in_monitor_only_mode(owner, pub_site, session):
    workspace_id, site_id = pub_site
    owner.post(f"/api/v1/sites/{site_id}/connector/install", json={})
    # Policy defaults to monitor_only; never overridden in this test.
    site = session.execute(select(Site).where(Site.id == site_id)).scalar_one()
    page = _seed_page(session, site)
    candidate = _seed_candidate(session, site, page, title="Monitor Only Candidate", description="Monitor only description.")
    recommendation = _seed_recommendation(session, site, page, candidate)
    session.commit()

    response = owner.post(f"/api/v1/sites/{site_id}/publishing/publish", json={"recommendation_id": recommendation.id})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "policy_denied"
