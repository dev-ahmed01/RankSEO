"""Deployment orchestration: recommendation -> signed manifest -> published
MetadataVersion, plus rollback and the emergency controls.

Every public function here is the single place a given action happens, so
the API layer and any future scheduled job call exactly the same logic —
there is no second, looser path to publishing.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..db import utcnow
from ..models import (
    RECOMMENDATION_PUBLISHED,
    RECOMMENDATION_ROLLBACK,
    VERSION_PUBLISHED,
    VERSION_ROLLED_BACK,
    ConnectorInstallation,
    DeploymentEvent,
    DeploymentManifest,
    MetadataCandidate,
    MetadataVersion,
    OptimisationRecommendation,
    Page,
    PublishingPolicy,
    Site,
    User,
)
from ..optimisation.recommendations import apply_transition, revalidate_before_publish
from ..security import stable_hash
from . import manifests
from .policy import PolicyDecision, evaluate_policy


class DeploymentError(Exception):
    def __init__(self, message: str, *, code: str = "deployment_error") -> None:
        super().__init__(message)
        self.code = code


class PolicyDeniedError(DeploymentError):
    def __init__(self, decision: PolicyDecision) -> None:
        super().__init__("; ".join(decision.reasons) or "Denied by publishing policy.", code="policy_denied")
        self.decision = decision


@dataclass(slots=True)
class PublishOutcome:
    metadata_version: MetadataVersion
    manifest_version: int
    policy_decision: PolicyDecision = field(default_factory=lambda: PolicyDecision(allowed=True))
    already_applied: bool = False


def _is_locking_backend(session: Session) -> bool:
    """``SELECT ... FOR UPDATE`` is only meaningful under real
    multi-connection concurrency (PostgreSQL in production). SQLite has no
    row-level locking and this codebase's dev/test suite runs
    single-threaded against it — the same dialect check `jobs.py` already
    uses for job claiming."""
    return session.get_bind().dialect.name == "postgresql"


def lock_site_for_publishing(session: Session, *, site_id: str) -> tuple[ConnectorInstallation, PublishingPolicy]:
    """Acquire (on PostgreSQL) row locks on this site's connector
    installation and publishing policy, serialising every publish,
    rollback, and freeze-toggle for the site against each other. This is
    the single choke point that makes "two concurrent publishes to the
    same site", "a rollback racing a publish", and "a freeze toggle racing
    a publish" all resolve to one strictly-ordered outcome instead of a
    race — callers must hold this lock before reading or writing any
    state the decision depends on, and must call it again (not reuse an
    earlier, possibly-stale object) at the start of every mutating
    operation.
    """
    installation_stmt = select(ConnectorInstallation).where(ConnectorInstallation.site_id == site_id)
    policy_stmt = select(PublishingPolicy).where(PublishingPolicy.site_id == site_id)
    if _is_locking_backend(session):
        installation_stmt = installation_stmt.with_for_update()
        policy_stmt = policy_stmt.with_for_update()
    installation = session.execute(installation_stmt).scalar_one()
    policy = session.execute(policy_stmt).scalar_one()
    return installation, policy


def _lock_recommendation(session: Session, *, recommendation_id: str) -> OptimisationRecommendation:
    stmt = select(OptimisationRecommendation).where(OptimisationRecommendation.id == recommendation_id)
    if _is_locking_backend(session):
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one()


def _lock_active_version_for_page(session: Session, *, site_id: str, page_id: str) -> MetadataVersion | None:
    stmt = (
        select(MetadataVersion)
        .where(MetadataVersion.site_id == site_id, MetadataVersion.page_id == page_id, MetadataVersion.state != VERSION_ROLLED_BACK)
        .order_by(MetadataVersion.version_number.desc())
        .limit(1)
    )
    if _is_locking_backend(session):
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def _increment_and_sign(
    session: Session, *, installation: ConnectorInstallation, idempotency_key: str, actor: User | None
) -> DeploymentManifest:
    installation.current_manifest_version += 1
    manifest = manifests.build_manifest(session, installation=installation)
    payload, signature = manifests.sign_manifest(installation, manifest)
    row = DeploymentManifest(
        workspace_id=installation.workspace_id,
        site_id=installation.site_id,
        version_number=manifest.version,
        payload=payload,
        signature=signature,
        idempotency_key=idempotency_key,
        created_by_id=actor.id if actor else None,
    )
    session.add(row)
    session.add(
        DeploymentEvent(
            workspace_id=installation.workspace_id, site_id=installation.site_id, event_type="manifest_signed",
            version_number=manifest.version, detail={"entry_count": len(manifest.entries)},
        )
    )
    session.flush()
    return row


def publish_recommendation(
    session: Session,
    *,
    recommendation: OptimisationRecommendation,
    installation: ConnectorInstallation,
    policy: PublishingPolicy,
    actor: User | None = None,
    bypass_policy: bool = False,
) -> PublishOutcome:
    """Publish a recommendation's selected candidate. Requires the
    recommendation to already be 'scheduled' (reached only through a human
    approve -> schedule, or policy-based auto-approval — see
    ``optimisation/recommendations.py``'s state machine).

    Always revalidates against current data first (the build contract's
    explicit requirement), then evaluates the deployment policy (skippable
    only with ``bypass_policy=True``, which the API never sets itself —
    present purely so a test can exercise the manifest/signing path in
    isolation from policy configuration).

    Concurrency-safe (Batch 2.1): acquires this site's publishing lock
    first (see ``lock_site_for_publishing``) and re-fetches the
    recommendation under its own row lock before re-checking its status —
    the caller's ``installation``/``policy``/``recommendation`` arguments
    are only used to find the right rows; every decision below is made
    from the freshly-locked copies, never from whatever the caller already
    had in memory. A second, concurrent call for the same recommendation
    blocks until the first one commits, then correctly sees
    ``status != "scheduled"`` and raises ``not_scheduled`` — it can never
    create a second version for the same publish. The idempotency key on
    ``deployment_manifests`` is a database-level backstop for the same
    guarantee, in case the lock is ever unavailable (SQLite) or bypassed.
    """
    installation, policy = lock_site_for_publishing(session, site_id=installation.site_id)
    recommendation = _lock_recommendation(session, recommendation_id=recommendation.id)

    if recommendation.status != "scheduled":
        raise DeploymentError(
            f"Recommendation is '{recommendation.status}', not 'scheduled'; it cannot be published yet.",
            code="not_scheduled",
        )
    if recommendation.selected_candidate_id is None:
        raise DeploymentError("Recommendation has no selected candidate.", code="no_candidate")

    idempotency_key = f"publish:{recommendation.id}"
    existing_manifest = session.execute(
        select(DeploymentManifest).where(DeploymentManifest.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing_manifest is not None:
        # A duplicate request for a recommendation that was *already*
        # published by an earlier call under this same lock (e.g. a
        # retried HTTP request after a slow response) — return the
        # original result rather than erroring or double-publishing.
        existing_version = session.execute(
            select(MetadataVersion).where(MetadataVersion.recommendation_id == recommendation.id, MetadataVersion.state != VERSION_ROLLED_BACK)
            .order_by(MetadataVersion.version_number.desc()).limit(1)
        ).scalar_one()
        return PublishOutcome(
            metadata_version=existing_version, manifest_version=existing_manifest.version_number,
            policy_decision=PolicyDecision(allowed=True), already_applied=True,
        )

    if not revalidate_before_publish(session, recommendation):
        raise DeploymentError(
            f"Revalidation failed just before publishing: {recommendation.status_note}",
            code="revalidation_failed",
        )

    candidate = session.get(MetadataCandidate, recommendation.selected_candidate_id)
    page = session.get(Page, recommendation.page_id)
    if candidate is None or page is None:
        raise DeploymentError("The target page or candidate no longer exists.", code="target_missing")

    decision = evaluate_policy(
        session, policy=policy, installation=installation, recommendation=recommendation,
        candidate=candidate, page=page,
    )
    if not decision.allowed and not bypass_policy:
        session.add(
            DeploymentEvent(
                workspace_id=installation.workspace_id, site_id=installation.site_id, event_type="publish_denied",
                detail={"reasons": decision.reasons, "recommendation_id": recommendation.id},
            )
        )
        session.flush()
        raise PolicyDeniedError(decision)

    # Safe under the site lock above: no other transaction can be reading
    # or writing this site's max(version_number) concurrently. The unique
    # constraint on (site_id, version_number) is the database-level
    # backstop if that ever stopped being true.
    next_version_number = (
        session.execute(
            select(MetadataVersion.version_number)
            .where(MetadataVersion.site_id == installation.site_id)
            .order_by(MetadataVersion.version_number.desc())
            .limit(1)
        ).scalar_one_or_none()
        or 0
    ) + 1

    metadata_version = MetadataVersion(
        workspace_id=installation.workspace_id, site_id=installation.site_id, page_id=page.id, page_url=page.url,
        page_url_hash=stable_hash(page.url), recommendation_id=recommendation.id, candidate_id=candidate.id,
        version_number=next_version_number, previous_title=page.title, previous_description=page.meta_description,
        published_title=candidate.title, published_description=candidate.description,
        approved_by_id=recommendation.status_changed_by_id, approved_at=recommendation.status_changed_at,
        deployed_at=utcnow(), state=VERSION_PUBLISHED,
    )
    session.add(metadata_version)
    try:
        session.flush()
        manifest_row = _increment_and_sign(session, installation=installation, idempotency_key=idempotency_key, actor=actor)
    except IntegrityError as exc:
        session.rollback()
        raise DeploymentError(
            "Another request already published this recommendation (idempotency key conflict).",
            code="duplicate_publish",
        ) from exc

    recommendation.deployment_version_id = metadata_version.id
    apply_transition(session, recommendation, RECOMMENDATION_PUBLISHED, actor=actor, note="Published to the connector manifest.")
    record_audit(
        session, workspace_id=installation.workspace_id, action="metadata.published", actor=actor,
        target_type="metadata_version", target_id=metadata_version.id,
        summary=f"Published version {next_version_number} for {page.url_path}",
        metadata={"manifest_version": manifest_row.version_number, "policy_mode": policy.mode},
    )
    session.flush()
    return PublishOutcome(metadata_version=metadata_version, manifest_version=manifest_row.version_number, policy_decision=decision)


def rollback_page(
    session: Session, *, site: Site, installation: ConnectorInstallation, page_id: str, actor: User | None = None, reason: str = "",
) -> dict[str, object]:
    """Roll back one page's live override. If an earlier still-active
    version exists for this page, it becomes current again (a true
    "restore previous version"); otherwise the page is simply removed from
    the next manifest, and the connector's documented fallback restores the
    site's native metadata — never a guess at what that text was.

    This always publishes a *new*, freshly-signed manifest with the next
    monotonic version number; it never edits or re-serves an old manifest,
    and never bypasses the signature path.

    Concurrency-safe (Batch 2.1): acquires the same site-wide publishing
    lock ``publish_recommendation`` does, so a rollback can never
    interleave with a concurrent publish for the same site, and locks the
    target page's current version row before mutating it — a second,
    concurrent rollback request for the same page blocks until the first
    commits, then correctly finds no active version left to roll back
    (``nothing_to_rollback``) instead of double-processing it.
    """
    installation, _policy = lock_site_for_publishing(session, site_id=installation.site_id)
    current = _lock_active_version_for_page(session, site_id=site.id, page_id=page_id)
    if current is None:
        raise DeploymentError("This page has no active published override to roll back.", code="nothing_to_rollback")

    idempotency_key = f"rollback:{page_id}:{current.id}"
    existing_manifest = session.execute(
        select(DeploymentManifest).where(DeploymentManifest.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing_manifest is not None:
        still_overridden = any(entry.url == current.page_url for entry in manifests.current_active_entries(session, site.id))
        return {
            "rolled_back_version": current.version_number, "manifest_version": existing_manifest.version_number,
            "restored_native": not still_overridden, "already_applied": True,
        }

    current.state = VERSION_ROLLED_BACK
    try:
        session.flush()
        manifest_row = _increment_and_sign(session, installation=installation, idempotency_key=idempotency_key, actor=actor)
    except IntegrityError as exc:
        session.rollback()
        raise DeploymentError(
            "Another request already rolled back this page's version (idempotency key conflict).",
            code="duplicate_rollback",
        ) from exc

    if current.recommendation_id:
        recommendation = session.get(OptimisationRecommendation, current.recommendation_id)
        if recommendation and recommendation.status in ("published", "measuring", "retained"):
            apply_transition(session, recommendation, RECOMMENDATION_ROLLBACK, actor=actor, note=reason or "Rolled back.")

    session.add(
        DeploymentEvent(
            workspace_id=site.workspace_id, site_id=site.id, event_type="rollback_published",
            version_number=manifest_row.version_number,
            detail={"page_id": page_id, "rolled_back_version": current.version_number, "reason": reason},
        )
    )
    record_audit(
        session, workspace_id=site.workspace_id, action="metadata.rolled_back", actor=actor,
        target_type="metadata_version", target_id=current.id,
        summary=f"Rolled back {current.page_url} (was version {current.version_number})",
        metadata={"manifest_version": manifest_row.version_number, "reason": reason},
    )
    session.flush()
    still_overridden = any(
        entry.url == current.page_url for entry in manifests.current_active_entries(session, site.id)
    )
    return {
        "rolled_back_version": current.version_number,
        "manifest_version": manifest_row.version_number,
        "restored_native": not still_overridden,
    }


def bulk_rollback(session: Session, *, site: Site, installation: ConnectorInstallation, page_ids: list[str], actor: User | None = None, reason: str = "") -> list[dict[str, object]]:
    results = []
    for page_id in page_ids:
        try:
            results.append({"page_id": page_id, **rollback_page(session, site=site, installation=installation, page_id=page_id, actor=actor, reason=reason)})
        except DeploymentError as exc:
            results.append({"page_id": page_id, "error": str(exc)})
    return results


def set_emergency_freeze(session: Session, *, installation: ConnectorInstallation, policy: PublishingPolicy, enabled: bool, actor: User | None = None) -> None:
    """Concurrency-safe (Batch 2.1): takes the same site-wide publishing
    lock as publish/rollback, so a freeze toggle can never race a
    concurrent publish — either the freeze is visible before the publish's
    own policy check runs, or the publish has already committed and the
    freeze applies starting with the next one."""
    installation, policy = lock_site_for_publishing(session, site_id=installation.site_id)
    installation.emergency_freeze = enabled
    policy.emergency_freeze = enabled
    record_audit(
        session, workspace_id=installation.workspace_id, action="publishing.emergency_freeze_changed", actor=actor,
        target_type="site", target_id=installation.site_id,
        summary=f"Emergency publishing freeze {'enabled' if enabled else 'disabled'}",
    )
    session.flush()


def disable_overrides(session: Session, *, installation: ConnectorInstallation, actor: User | None = None) -> int:
    """Disable the integration: roll back every active page in one go, so the
    connector's next fetch restores native metadata site-wide. Returns the
    number of pages rolled back. Documented as not instantaneous — it takes
    effect once the connector next polls and applies cache invalidation, per
    its own documented refresh behaviour (see docs/CONNECTOR_SDK.md)."""
    site = session.get(Site, installation.site_id)
    active_pages = {e.url for e in manifests.current_active_entries(session, installation.site_id)}
    page_ids = [
        p.id for p in session.execute(select(Page).where(Page.site_id == installation.site_id, Page.url.in_(active_pages))).scalars()
    ] if active_pages else []
    bulk_rollback(session, site=site, installation=installation, page_ids=page_ids, actor=actor, reason="Integration disabled")
    installation.status = "disabled"
    installation.publishing_enabled = False
    record_audit(
        session, workspace_id=installation.workspace_id, action="connector.disabled", actor=actor,
        target_type="site", target_id=installation.site_id, summary=f"Connector disabled; {len(page_ids)} page(s) rolled back",
    )
    session.flush()
    return len(page_ids)
