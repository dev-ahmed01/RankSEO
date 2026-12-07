"""Phase 5 — the embedded website optimisation connector's HTTP surface.

Split cleanly into two trust boundaries:

- **Admin routes** (``/sites/{site_id}/connector/...``,
  ``/sites/{site_id}/publishing/...``): authenticated workspace members only,
  resolved through ``SiteDep``/``SiteEditorDep``/``SiteOwnerDep`` exactly like
  every other tenant-scoped router — cross-tenant ids 404.
- **Connector routes** (``/connector/...``): authenticated by a scoped
  bearer credential instead of a session cookie, and carry **no** ``site_id``
  parameter at all. The site is resolved entirely from which credential
  authenticated the request (see ``deps.py``'s ``ConnectorPrincipal``), which
  is what makes cross-tenant manifest access structurally impossible rather
  than merely checked.
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter
from sqlalchemy import func, select

from ..audit import record_audit
from ..db import utcnow
from ..deps import (
    ConnectorAckDep,
    ConnectorHeartbeatDep,
    ConnectorManifestReadDep,
    PaginationDep,
    SessionDep,
    SiteDep,
    SiteEditorDep,
    SiteOwnerDep,
    api_error,
)
from ..models import (
    VERSION_ACKNOWLEDGED,
    VERSION_PUBLISHED,
    ConnectorCredential,
    ConnectorInstallation,
    DeploymentEvent,
    DeploymentManifest,
    DeploymentVerificationResult,
    MetadataVersion,
    OptimisationRecommendation,
    PublishingPolicy,
)
from ..optimisation.recommendations import TransitionError, apply_transition
from ..publish import deployment, manifests
from ..publish.policy import default_policy_for
from ..publish.signing import issue_keypair
from ..publish.verification import verify_deployment
from ..schemas import (
    BulkRollbackRequest,
    ConnectorAckRequest,
    ConnectorCredentialCreatedOut,
    ConnectorCredentialCreateRequest,
    ConnectorCredentialOut,
    ConnectorHeartbeatRequest,
    ConnectorInstallationOut,
    ConnectorInstallRequest,
    ConnectorManifestOut,
    DeploymentEventOut,
    DeploymentVerificationResultOut,
    EmergencyFreezeRequest,
    MetadataVersionOut,
    PageMeta,
    Paginated,
    PublishingPolicyOut,
    PublishRequest,
    PublishResultOut,
    RollbackRequest,
    UpdatePublishingPolicyRequest,
)
from ..security import generate_token, hash_token

router = APIRouter(tags=["publishing"])


def _get_installation(db: SessionDep, site_id: str) -> ConnectorInstallation:
    row = db.execute(select(ConnectorInstallation).where(ConnectorInstallation.site_id == site_id)).scalar_one_or_none()
    if row is None:
        raise api_error(404, "connector_not_installed", "No connector is installed for this site yet.", hint=f"POST /api/v1/sites/{site_id}/connector/install")
    return row


def _get_policy(db: SessionDep, site_id: str, workspace_id: str) -> PublishingPolicy:
    row = db.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == site_id)).scalar_one_or_none()
    if row is None:
        row = default_policy_for(site_id, workspace_id)
        db.add(row)
        db.flush()
    return row


# ============================================================ admin: connector
@router.post("/sites/{site_id}/connector/install", response_model=ConnectorInstallationOut, status_code=201)
def install_connector(payload: ConnectorInstallRequest, context: SiteOwnerDep, db: SessionDep) -> ConnectorInstallationOut:
    existing = db.execute(select(ConnectorInstallation).where(ConnectorInstallation.site_id == context.id)).scalar_one_or_none()
    if existing is not None:
        raise api_error(409, "connector_already_installed", "A connector is already installed for this site.")
    keypair = issue_keypair()
    row = ConnectorInstallation(
        workspace_id=context.workspace_id, site_id=context.id, framework=payload.framework, status="pending",
        signing_public_key=keypair.public_key_b64, signing_private_key_encrypted=keypair.private_key_encrypted,
        installed_by_id=context.workspace.principal.user.id,
    )
    db.add(row)
    _get_policy(db, context.id, context.workspace_id)
    record_audit(
        db, workspace_id=context.workspace_id, action="connector.installed", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary=f"Installed a {payload.framework} connector",
    )
    db.commit()
    return ConnectorInstallationOut.model_validate(row)


@router.get("/sites/{site_id}/connector", response_model=ConnectorInstallationOut)
def get_connector(context: SiteDep, db: SessionDep) -> ConnectorInstallationOut:
    return ConnectorInstallationOut.model_validate(_get_installation(db, context.id))


@router.post("/sites/{site_id}/connector/rotate-key", response_model=ConnectorInstallationOut)
def rotate_connector_key(context: SiteOwnerDep, db: SessionDep) -> ConnectorInstallationOut:
    """Issue a fresh keypair. Every manifest signed with the old key becomes
    unverifiable by the connector from this point on, so the connector must
    fetch the new public key (via its next authenticated manifest fetch)
    before it can trust anything new. The build contract's documented
    rotation path — not an emergency revoke (use the freeze endpoint for
    that, which is immediate)."""
    installation = _get_installation(db, context.id)
    keypair = issue_keypair()
    installation.signing_public_key = keypair.public_key_b64
    installation.signing_private_key_encrypted = keypair.private_key_encrypted
    installation.signing_key_rotated_at = utcnow()
    record_audit(
        db, workspace_id=context.workspace_id, action="connector.key_rotated", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary="Rotated the manifest signing key",
    )
    db.commit()
    return ConnectorInstallationOut.model_validate(installation)


@router.post("/sites/{site_id}/connector/enable", response_model=ConnectorInstallationOut)
def enable_connector_publishing(context: SiteOwnerDep, db: SessionDep) -> ConnectorInstallationOut:
    """The second, independent opt-in required before policy-based
    automation can ever auto-publish (see ``publish/policy.py``). Merely
    switching the policy mode is never enough on its own."""
    installation = _get_installation(db, context.id)
    installation.publishing_enabled = True
    installation.status = "connected"
    record_audit(
        db, workspace_id=context.workspace_id, action="connector.publishing_enabled", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary="Enabled publishing for this connector",
    )
    db.commit()
    return ConnectorInstallationOut.model_validate(installation)


@router.post("/sites/{site_id}/connector/disable")
def disable_connector(context: SiteOwnerDep, db: SessionDep) -> dict[str, object]:
    """Disable the integration entirely. Rolls back every active page's
    override in one pass so native metadata is restored site-wide, then
    marks the connector disabled (every credential immediately stops
    working, since credential auth checks installation.status)."""
    installation = _get_installation(db, context.id)
    pages_rolled_back = deployment.disable_overrides(db, installation=installation, actor=context.workspace.principal.user)
    db.commit()
    return {"connector": ConnectorInstallationOut.model_validate(installation).model_dump(mode="json"), "pages_rolled_back": pages_rolled_back}


@router.post("/sites/{site_id}/connector/credentials", response_model=ConnectorCredentialCreatedOut, status_code=201)
def create_connector_credential(
    payload: ConnectorCredentialCreateRequest, context: SiteOwnerDep, db: SessionDep
) -> ConnectorCredentialCreatedOut:
    _get_installation(db, context.id)
    token = generate_token()
    row = ConnectorCredential(
        workspace_id=context.workspace_id, site_id=context.id, label=payload.label, scopes=payload.scopes,
        token_hash=hash_token(token), token_prefix=token[:12],
        created_by_id=context.workspace.principal.user.id,
        expires_at=utcnow() + timedelta(days=payload.expires_in_days) if payload.expires_in_days else None,
    )
    db.add(row)
    record_audit(
        db, workspace_id=context.workspace_id, action="connector.credential_created", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary=f"Created connector credential '{payload.label}' ({', '.join(payload.scopes)})",
    )
    db.commit()
    return ConnectorCredentialCreatedOut(credential=ConnectorCredentialOut.model_validate(row), token=token)


@router.get("/sites/{site_id}/connector/credentials", response_model=list[ConnectorCredentialOut])
def list_connector_credentials(context: SiteDep, db: SessionDep) -> list[ConnectorCredentialOut]:
    rows = db.execute(
        select(ConnectorCredential).where(ConnectorCredential.site_id == context.id).order_by(ConnectorCredential.created_at.desc())
    ).scalars()
    return [ConnectorCredentialOut.model_validate(r) for r in rows]


@router.post("/sites/{site_id}/connector/credentials/{credential_id}/revoke", response_model=ConnectorCredentialOut)
def revoke_connector_credential(credential_id: str, context: SiteOwnerDep, db: SessionDep) -> ConnectorCredentialOut:
    row = db.execute(
        select(ConnectorCredential).where(ConnectorCredential.id == credential_id, ConnectorCredential.site_id == context.id)
    ).scalar_one_or_none()
    if row is None:
        raise api_error(404, "credential_not_found", "Credential not found.")
    row.revoked_at = utcnow()
    record_audit(
        db, workspace_id=context.workspace_id, action="connector.credential_revoked", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary=f"Revoked connector credential '{row.label}'",
    )
    db.commit()
    return ConnectorCredentialOut.model_validate(row)


# ============================================================ admin: policy
@router.get("/sites/{site_id}/publishing/policy", response_model=PublishingPolicyOut)
def get_publishing_policy(context: SiteDep, db: SessionDep) -> PublishingPolicyOut:
    row = _get_policy(db, context.id, context.workspace_id)
    db.commit()
    return PublishingPolicyOut.model_validate(row)


@router.put("/sites/{site_id}/publishing/policy", response_model=PublishingPolicyOut)
def update_publishing_policy(payload: UpdatePublishingPolicyRequest, context: SiteEditorDep, db: SessionDep) -> PublishingPolicyOut:
    row = _get_policy(db, context.id, context.workspace_id)
    previous = {"mode": row.mode, "min_quality_score": row.min_quality_score}
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, field, value)
    row.updated_by_id = context.workspace.principal.user.id
    record_audit(
        db, workspace_id=context.workspace_id, action="publishing_policy.updated", actor=context.workspace.principal.user,
        target_type="site", target_id=context.id, summary=f"Updated publishing policy (mode={row.mode})",
        previous_value=previous, new_value={"mode": row.mode, "min_quality_score": row.min_quality_score},
    )
    db.commit()
    return PublishingPolicyOut.model_validate(row)


@router.post("/sites/{site_id}/publishing/emergency-freeze", response_model=PublishingPolicyOut)
def set_emergency_freeze(payload: EmergencyFreezeRequest, context: SiteOwnerDep, db: SessionDep) -> PublishingPolicyOut:
    installation = _get_installation(db, context.id)
    policy = _get_policy(db, context.id, context.workspace_id)
    deployment.set_emergency_freeze(db, installation=installation, policy=policy, enabled=payload.enabled, actor=context.workspace.principal.user)
    db.commit()
    return PublishingPolicyOut.model_validate(policy)


# ============================================================ admin: publish/rollback
@router.post("/sites/{site_id}/publishing/publish", response_model=PublishResultOut)
def publish(payload: PublishRequest, context: SiteEditorDep, db: SessionDep) -> PublishResultOut:
    installation = _get_installation(db, context.id)
    policy = _get_policy(db, context.id, context.workspace_id)
    recommendation = db.execute(
        select(OptimisationRecommendation).where(
            OptimisationRecommendation.id == payload.recommendation_id, OptimisationRecommendation.site_id == context.id
        )
    ).scalar_one_or_none()
    if recommendation is None:
        raise api_error(404, "recommendation_not_found", "Recommendation not found.")

    if recommendation.status not in ("approved", "scheduled"):
        raise api_error(409, "not_ready_to_publish", f"Recommendation is '{recommendation.status}'; approve and schedule it first.")
    if recommendation.status == "approved":
        try:
            apply_transition(db, recommendation, "scheduled", actor=context.workspace.principal.user, note="Scheduled for immediate publishing.")
        except TransitionError as exc:
            raise api_error(409, "invalid_transition", str(exc)) from exc

    try:
        outcome = deployment.publish_recommendation(
            db, recommendation=recommendation, installation=installation, policy=policy, actor=context.workspace.principal.user,
        )
    except deployment.PolicyDeniedError as exc:
        db.commit()
        raise api_error(409, "policy_denied", str(exc), hint="; ".join(exc.decision.reasons)) from exc
    except deployment.DeploymentError as exc:
        db.commit()
        raise api_error(409, exc.code, str(exc)) from exc

    db.commit()
    return PublishResultOut(
        metadata_version=MetadataVersionOut.model_validate(outcome.metadata_version), manifest_version=outcome.manifest_version,
        policy_allowed=outcome.policy_decision.allowed, policy_reasons=outcome.policy_decision.reasons,
    )


@router.post("/sites/{site_id}/publishing/rollback")
def rollback(payload: RollbackRequest, context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    installation = _get_installation(db, context.id)
    try:
        result = deployment.rollback_page(
            db, site=context.site, installation=installation, page_id=payload.page_id,
            actor=context.workspace.principal.user, reason=payload.reason or "",
        )
    except deployment.DeploymentError as exc:
        raise api_error(409, exc.code, str(exc)) from exc
    db.commit()
    return result


@router.post("/sites/{site_id}/publishing/rollback/bulk")
def bulk_rollback(payload: BulkRollbackRequest, context: SiteEditorDep, db: SessionDep) -> dict[str, object]:
    installation = _get_installation(db, context.id)
    results = deployment.bulk_rollback(
        db, site=context.site, installation=installation, page_ids=payload.page_ids,
        actor=context.workspace.principal.user, reason=payload.reason or "",
    )
    db.commit()
    return {"results": results}


# ============================================================ admin: history
@router.get("/sites/{site_id}/publishing/versions", response_model=Paginated[MetadataVersionOut])
def list_versions(context: SiteDep, db: SessionDep, paging: PaginationDep, page_id: str | None = None) -> Paginated[MetadataVersionOut]:
    filters = [MetadataVersion.site_id == context.id]
    if page_id:
        filters.append(MetadataVersion.page_id == page_id)
    total = db.execute(select(func.count(MetadataVersion.id)).where(*filters)).scalar_one()
    rows = list(
        db.execute(
            select(MetadataVersion).where(*filters).order_by(MetadataVersion.version_number.desc()).limit(paging.limit).offset(paging.offset)
        ).scalars()
    )
    return Paginated[MetadataVersionOut](
        items=[MetadataVersionOut.model_validate(r) for r in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort="version_number", order="desc"),
    )


@router.get("/sites/{site_id}/publishing/events", response_model=Paginated[DeploymentEventOut])
def list_events(context: SiteDep, db: SessionDep, paging: PaginationDep) -> Paginated[DeploymentEventOut]:
    total = db.execute(select(func.count(DeploymentEvent.id)).where(DeploymentEvent.site_id == context.id)).scalar_one()
    rows = list(
        db.execute(
            select(DeploymentEvent).where(DeploymentEvent.site_id == context.id).order_by(DeploymentEvent.created_at.desc())
            .limit(paging.limit).offset(paging.offset)
        ).scalars()
    )
    return Paginated[DeploymentEventOut](
        items=[DeploymentEventOut.model_validate(r) for r in rows],
        meta=PageMeta(total=int(total), limit=paging.limit, offset=paging.offset, has_more=paging.offset + len(rows) < int(total), sort="created_at", order="desc"),
    )


@router.post("/sites/{site_id}/publishing/versions/{version_id}/verify", response_model=DeploymentVerificationResultOut)
def verify_version(version_id: str, context: SiteEditorDep, db: SessionDep) -> DeploymentVerificationResultOut:
    version = db.execute(
        select(MetadataVersion).where(MetadataVersion.id == version_id, MetadataVersion.site_id == context.id)
    ).scalar_one_or_none()
    if version is None:
        raise api_error(404, "version_not_found", "Metadata version not found.")
    result = verify_deployment(db, metadata_version=version)
    db.commit()
    return DeploymentVerificationResultOut.model_validate(result)


@router.get("/sites/{site_id}/publishing/versions/{version_id}/verification", response_model=DeploymentVerificationResultOut | None)
def get_verification(version_id: str, context: SiteDep, db: SessionDep) -> DeploymentVerificationResultOut | None:
    version = db.execute(
        select(MetadataVersion).where(MetadataVersion.id == version_id, MetadataVersion.site_id == context.id)
    ).scalar_one_or_none()
    if version is None:
        raise api_error(404, "version_not_found", "Metadata version not found.")
    latest = db.execute(
        select(DeploymentVerificationResult).where(DeploymentVerificationResult.metadata_version_id == version.id)
        .order_by(DeploymentVerificationResult.checked_at.desc()).limit(1)
    ).scalar_one_or_none()
    return DeploymentVerificationResultOut.model_validate(latest) if latest else None


# ============================================================ connector-facing
@router.get("/connector/manifest", response_model=ConnectorManifestOut)
def connector_get_manifest(principal: ConnectorManifestReadDep, db: SessionDep) -> ConnectorManifestOut:
    manifest_row = db.execute(
        select(DeploymentManifest).where(
            DeploymentManifest.site_id == principal.site.id, DeploymentManifest.version_number == principal.installation.current_manifest_version
        )
    ).scalar_one_or_none()
    if manifest_row is None:
        # No publish has happened yet: sign and return an empty-state manifest
        # (version 0) rather than a 404, so a freshly installed connector
        # always has something valid to verify against.
        manifest = manifests.build_manifest(db, installation=principal.installation)
        payload, signature = manifests.sign_manifest(principal.installation, manifest)
        return ConnectorManifestOut(payload=payload, signature=signature)
    db.add(DeploymentEvent(workspace_id=principal.site.workspace_id, site_id=principal.site.id, event_type="manifest_fetched", version_number=manifest_row.version_number, credential_id=principal.credential.id, detail={}))
    principal.installation.last_sync_at = utcnow()
    db.commit()
    return ConnectorManifestOut(payload=manifest_row.payload, signature=manifest_row.signature)


@router.post("/connector/heartbeat")
def connector_heartbeat(payload: ConnectorHeartbeatRequest, principal: ConnectorHeartbeatDep, db: SessionDep) -> dict[str, object]:
    principal.installation.last_heartbeat_at = utcnow()
    principal.installation.last_heartbeat_payload = payload.model_dump()
    if principal.installation.status == "pending":
        principal.installation.status = "connected"
    db.add(DeploymentEvent(workspace_id=principal.site.workspace_id, site_id=principal.site.id, event_type="heartbeat", credential_id=principal.credential.id, detail=payload.model_dump()))
    db.commit()
    return {"status": "ok", "current_manifest_version": principal.installation.current_manifest_version}


@router.post("/connector/ack")
def connector_ack(payload: ConnectorAckRequest, principal: ConnectorAckDep, db: SessionDep) -> dict[str, object]:
    installation = principal.installation
    db.add(
        DeploymentEvent(
            workspace_id=principal.site.workspace_id, site_id=principal.site.id, event_type="ack",
            version_number=payload.version_number, credential_id=principal.credential.id,
            detail={"applied": payload.applied, **(payload.detail or {})},
        )
    )
    caught_up = payload.applied and payload.version_number == installation.current_manifest_version
    acknowledged_count = 0
    if caught_up:
        rows = db.execute(
            select(MetadataVersion).where(MetadataVersion.site_id == principal.site.id, MetadataVersion.state == VERSION_PUBLISHED)
        ).scalars()
        now = utcnow()
        for row in rows:
            row.state = VERSION_ACKNOWLEDGED
            row.acknowledged_at = now
            acknowledged_count += 1
    db.commit()
    return {"status": "ok", "caught_up": caught_up, "acknowledged_count": acknowledged_count}
