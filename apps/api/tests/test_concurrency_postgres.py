"""Genuine concurrent integration tests against PostgreSQL (Batch 2.1).

Not mocked, not SQLite: two real threads, each with its own connection and
its own ``Session``, racing against the same PostgreSQL database, with a
``threading.Barrier`` used to maximise actual overlap between the two
transactions rather than relying on timing luck.

Requires a real PostgreSQL reachable at ``RANKSEO_TEST_POSTGRES_URL``
(defaults to the same credentials `compose.yaml` already uses for local
dev: ``postgresql+psycopg://rankseo:rankseo@localhost:5432/rankseo``, but
against a dedicated throwaway database/schema so it never touches real
data). If that connection cannot be made, every test here is skipped with
an explicit reason — never silently treated as passed. Run with:

    docker compose up -d db
    cd apps/api
    RANKSEO_TEST_POSTGRES_URL=postgresql+psycopg://rankseo:rankseo@localhost:5432/rankseo_concurrency_test \
        python -m pytest -q tests/test_concurrency_postgres.py
"""

from __future__ import annotations

import os
import threading
import uuid

import pytest

POSTGRES_URL = os.environ.get(
    "RANKSEO_TEST_POSTGRES_URL", "postgresql+psycopg://rankseo:rankseo@localhost:5432/rankseo_concurrency_test"
)


def _postgres_available() -> bool:
    try:
        from sqlalchemy import create_engine

        # A short, explicit connect timeout: an unreachable host/port must
        # fail fast so the rest of the suite is never blocked waiting on
        # this optional check.
        engine = create_engine(POSTGRES_URL, pool_pre_ping=True, connect_args={"connect_timeout": 10})
        with engine.connect():
            pass
        engine.dispose()
        return True
    except Exception:  # noqa: BLE001 - any connection failure means "skip", not "fail"
        return False


pytestmark = pytest.mark.skipif(
    not _postgres_available(),
    reason=(
        f"No reachable PostgreSQL at RANKSEO_TEST_POSTGRES_URL ({POSTGRES_URL}). "
        "These are genuine concurrency tests and are SKIPPED, not passed, without a real "
        "PostgreSQL instance — see docs/CONCURRENCY_HARDENING.md for how to run them."
    ),
)


@pytest.fixture(scope="module")
def pg_engine():
    from sqlalchemy import create_engine

    from rankseo import models  # noqa: F401 - populates Base.metadata by importing every table
    from rankseo.db import Base

    engine = create_engine(POSTGRES_URL, pool_size=10, max_overflow=10)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def pg_session_factory(pg_engine):
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)


def _seed_publish_ready(session_factory):
    """Seeds a site with a connector, an approval-required policy, and one
    page/candidate/recommendation approved and ready to schedule — then
    commits and closes, returning only plain IDs so each thread opens its
    own fresh session against them."""
    from rankseo.models import (
        CANDIDATE_SELECTED,
        RECOMMENDATION_APPROVED,
        ConnectorInstallation,
        MetadataCandidate,
        OptimisationRecommendation,
        Page,
        Site,
        Workspace,
    )
    from rankseo.publish.policy import default_policy_for
    from rankseo.publish.signing import issue_keypair

    session = session_factory()
    try:
        unique = uuid.uuid4().hex[:8]
        workspace = Workspace(name="Concurrency fixture", slug=f"concurrency-{unique}", kind="live")
        session.add(workspace)
        session.flush()
        origin = f"https://concurrency-{unique}.test"
        site = Site(
            workspace_id=workspace.id, name="Concurrency site", origin=origin, url_prefix=f"{origin}/",
            property_key=f"{origin}/", is_verified=True, authorisation_confirmed=True,
        )
        session.add(site)
        session.flush()
        page = Page(workspace_id=workspace.id, site_id=site.id, url=f"{origin}/rooms", url_path="/rooms")
        session.add(page)
        session.flush()
        keypair = issue_keypair()
        installation = ConnectorInstallation(
            workspace_id=workspace.id, site_id=site.id, signing_public_key=keypair.public_key_b64,
            signing_private_key_encrypted=keypair.private_key_encrypted, status="connected",
        )
        session.add(installation)
        policy = default_policy_for(site.id, workspace.id)
        policy.mode = "approval_required"
        policy.min_quality_score = 0.0
        policy.min_evidence_confidence = "low"
        policy.max_changes_per_period = 1000
        session.add(policy)
        candidate = MetadataCandidate(
            workspace_id=workspace.id, site_id=site.id, page_id=page.id, strategy="primary_keyword_alignment",
            title="Concurrency Test Title", description="Concurrency test description.", score=90.0,
            confidence="high", hard_failures=[], warnings=[], status=CANDIDATE_SELECTED, content_fingerprint=uuid.uuid4().hex[:40],
        )
        session.add(candidate)
        session.flush()
        recommendation = OptimisationRecommendation(
            workspace_id=workspace.id, site_id=site.id, page_id=page.id, selected_candidate_id=candidate.id,
            status=RECOMMENDATION_APPROVED, quality_score=candidate.score,
        )
        session.add(recommendation)
        session.commit()
        return {
            "workspace_id": workspace.id, "site_id": site.id, "page_id": page.id, "installation_id": installation.id,
            "recommendation_id": recommendation.id,
        }
    finally:
        session.close()


def test_two_concurrent_publishes_of_the_same_recommendation_never_create_two_versions(pg_session_factory):
    """The headline race: two requests both see status=='scheduled' and
    both attempt to publish at the same instant. Exactly one must succeed
    in creating a MetadataVersion; the other must either see
    not_scheduled (lock serialised them) or already_applied (the
    idempotency backstop)."""
    from sqlalchemy import select

    from rankseo.models import ConnectorInstallation, MetadataVersion, OptimisationRecommendation, PublishingPolicy
    from rankseo.optimisation.recommendations import apply_transition
    from rankseo.publish.deployment import DeploymentError, publish_recommendation

    ids = _seed_publish_ready(pg_session_factory)
    setup_session = pg_session_factory()
    try:
        recommendation = setup_session.get(OptimisationRecommendation, ids["recommendation_id"])
        apply_transition(setup_session, recommendation, "scheduled")
        setup_session.commit()
    finally:
        setup_session.close()

    barrier = threading.Barrier(2)
    results: list[object] = [None, None]
    errors: list[Exception | None] = [None, None]

    def worker(index: int) -> None:
        session = pg_session_factory()
        try:
            installation = session.execute(select(ConnectorInstallation).where(ConnectorInstallation.id == ids["installation_id"])).scalar_one()
            policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == ids["site_id"])).scalar_one()
            recommendation = session.get(OptimisationRecommendation, ids["recommendation_id"])
            barrier.wait(timeout=180)
            outcome = publish_recommendation(session, recommendation=recommendation, installation=installation, policy=policy)
            session.commit()
            results[index] = outcome
        except DeploymentError as exc:
            session.rollback()
            errors[index] = exc
        except Exception as exc:  # noqa: BLE001 - diagnostic: never let an unexpected error vanish in a thread
            session.rollback()
            errors[index] = exc
        finally:
            session.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=240)

    succeeded = [r for r in results if r is not None]
    failed = [e for e in errors if e is not None]
    error_detail = [f"{type(e).__name__}({getattr(e, 'code', '?')}): {e}" for e in errors if e is not None]
    assert len(succeeded) + len(failed) == 2, f"both threads must resolve; results={results} errors={errors}"
    assert len(succeeded) >= 1, f"at least one concurrent publish must succeed; errors were: {error_detail}"
    for exc in failed:
        assert isinstance(exc, DeploymentError), f"unexpected exception type: {type(exc).__name__}: {exc}"
        assert exc.code in ("not_scheduled", "duplicate_publish"), f"unexpected DeploymentError code: {exc.code}: {exc}"

    verify_session = pg_session_factory()
    try:
        versions = list(verify_session.execute(select(MetadataVersion).where(MetadataVersion.recommendation_id == ids["recommendation_id"])).scalars())
        assert len(versions) == 1, f"exactly one MetadataVersion must exist, found {len(versions)}"
    finally:
        verify_session.close()


def test_concurrent_publish_and_rollback_never_corrupt_the_manifest(pg_session_factory):
    """Publish succeeds first (sequential setup), then a rollback and a
    second publish attempt (for a brand new recommendation on the same
    page) race each other — the site lock must serialise them so the
    manifest version counter never collides and the page ends up in
    exactly one well-defined state, not a torn mix of both."""
    from sqlalchemy import select

    from rankseo.models import (
        CANDIDATE_SELECTED,
        RECOMMENDATION_APPROVED,
        ConnectorInstallation,
        DeploymentManifest,
        MetadataCandidate,
        OptimisationRecommendation,
        PublishingPolicy,
    )
    from rankseo.optimisation.recommendations import apply_transition
    from rankseo.publish.deployment import publish_recommendation, rollback_page

    ids = _seed_publish_ready(pg_session_factory)
    setup_session = pg_session_factory()
    try:
        recommendation = setup_session.get(OptimisationRecommendation, ids["recommendation_id"])
        apply_transition(setup_session, recommendation, "scheduled")
        installation = setup_session.get(ConnectorInstallation, ids["installation_id"])
        policy = setup_session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == ids["site_id"])).scalar_one()
        publish_recommendation(setup_session, recommendation=recommendation, installation=installation, policy=policy)
        setup_session.commit()

        # A second candidate/recommendation for the SAME page, approved and scheduled.
        candidate2 = MetadataCandidate(
            workspace_id=ids["workspace_id"], site_id=ids["site_id"], page_id=ids["page_id"], strategy="benefit_driven",
            title="Second Concurrency Candidate", description="Second description.", score=85.0, confidence="high",
            hard_failures=[], warnings=[], status=CANDIDATE_SELECTED, content_fingerprint=uuid.uuid4().hex[:40],
        )
        setup_session.add(candidate2)
        setup_session.flush()
        recommendation2 = OptimisationRecommendation(
            workspace_id=ids["workspace_id"], site_id=ids["site_id"], page_id=ids["page_id"], selected_candidate_id=candidate2.id,
            status=RECOMMENDATION_APPROVED, quality_score=candidate2.score,
        )
        setup_session.add(recommendation2)
        setup_session.commit()
        recommendation2_id = recommendation2.id
        apply_transition(setup_session, setup_session.get(OptimisationRecommendation, recommendation2_id), "scheduled")
        setup_session.commit()
    finally:
        setup_session.close()

    from sqlalchemy import select as _select

    barrier = threading.Barrier(2)
    outcomes: list[object] = [None, None]
    errors: list[Exception | None] = [None, None]

    def rollback_worker() -> None:
        session = pg_session_factory()
        try:
            from rankseo.models import Site

            site = session.get(Site, ids["site_id"])
            installation = session.get(ConnectorInstallation, ids["installation_id"])
            barrier.wait(timeout=180)
            outcomes[0] = rollback_page(session, site=site, installation=installation, page_id=ids["page_id"])
            session.commit()
        except Exception as exc:  # noqa: BLE001 - diagnostic: never let an unexpected error vanish in a thread
            session.rollback()
            errors[0] = exc
        finally:
            session.close()

    def publish_worker() -> None:
        session = pg_session_factory()
        try:
            installation = session.get(ConnectorInstallation, ids["installation_id"])
            policy = session.execute(_select(PublishingPolicy).where(PublishingPolicy.site_id == ids["site_id"])).scalar_one()
            recommendation2 = session.get(OptimisationRecommendation, recommendation2_id)
            barrier.wait(timeout=180)
            outcomes[1] = publish_recommendation(session, recommendation=recommendation2, installation=installation, policy=policy)
            session.commit()
        except Exception as exc:  # noqa: BLE001 - diagnostic: never let an unexpected error vanish in a thread
            session.rollback()
            errors[1] = exc
        finally:
            session.close()

    threads = [threading.Thread(target=rollback_worker), threading.Thread(target=publish_worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=240)

    # Both operations are legitimate and independent (one rolls back the
    # FIRST version, the other publishes a brand-new SECOND recommendation)
    # so both may succeed — the only non-negotiable guarantee is that the
    # manifest version numbers end up distinct and sequential, never
    # colliding or applied out of order.
    verify_session = pg_session_factory()
    try:
        manifest_versions = [
            m.version_number for m in verify_session.execute(
                select(DeploymentManifest).where(DeploymentManifest.site_id == ids["site_id"])
            ).scalars()
        ]
        assert len(manifest_versions) == len(set(manifest_versions)), f"manifest version numbers must never collide: {manifest_versions}"
        assert manifest_versions == sorted(manifest_versions), f"manifest versions must be allocated in order: {manifest_versions}"
    finally:
        verify_session.close()


def test_concurrent_freeze_toggle_and_publish_resolve_to_one_consistent_outcome(pg_session_factory):
    """A publish and a freeze-enable racing each other must resolve
    deterministically: either the publish commits before the freeze takes
    effect, or the freeze is visible and the publish is denied — never a
    published version that the policy claims was frozen the whole time."""
    from sqlalchemy import select

    from rankseo.models import ConnectorInstallation, MetadataVersion, OptimisationRecommendation, PublishingPolicy
    from rankseo.optimisation.recommendations import apply_transition
    from rankseo.publish.deployment import (
        DeploymentError,
        publish_recommendation,
        set_emergency_freeze,
    )

    ids = _seed_publish_ready(pg_session_factory)
    setup_session = pg_session_factory()
    try:
        recommendation = setup_session.get(OptimisationRecommendation, ids["recommendation_id"])
        apply_transition(setup_session, recommendation, "scheduled")
        setup_session.commit()
    finally:
        setup_session.close()

    barrier = threading.Barrier(2)
    outcomes: list[object] = [None, None]
    errors: list[Exception | None] = [None, None]

    def freeze_worker() -> None:
        session = pg_session_factory()
        try:
            installation = session.get(ConnectorInstallation, ids["installation_id"])
            policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == ids["site_id"])).scalar_one()
            barrier.wait(timeout=180)
            set_emergency_freeze(session, installation=installation, policy=policy, enabled=True)
            session.commit()
            outcomes[0] = "frozen"
        except Exception as exc:  # noqa: BLE001 - diagnostic: never let an unexpected error vanish in a thread
            session.rollback()
            errors[0] = exc
        finally:
            session.close()

    def publish_worker() -> None:
        session = pg_session_factory()
        try:
            installation = session.get(ConnectorInstallation, ids["installation_id"])
            policy = session.execute(select(PublishingPolicy).where(PublishingPolicy.site_id == ids["site_id"])).scalar_one()
            recommendation = session.get(OptimisationRecommendation, ids["recommendation_id"])
            barrier.wait(timeout=180)
            outcomes[1] = publish_recommendation(session, recommendation=recommendation, installation=installation, policy=policy)
            session.commit()
        except Exception as exc:  # noqa: BLE001 - diagnostic: never let an unexpected error vanish in a thread
            session.rollback()
            errors[1] = exc
        finally:
            session.close()

    threads = [threading.Thread(target=freeze_worker), threading.Thread(target=publish_worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=240)

    # Consistency check: if the publish succeeded, there must be exactly
    # one version; if it failed due to the freeze, there must be none.
    verify_session = pg_session_factory()
    try:
        versions = list(verify_session.execute(select(MetadataVersion).where(MetadataVersion.recommendation_id == ids["recommendation_id"])).scalars())
        if outcomes[1] is not None:
            assert len(versions) == 1
        else:
            assert len(versions) == 0
            assert errors[1] is not None, "publish neither succeeded nor recorded an error"
            assert isinstance(errors[1], DeploymentError), f"unexpected exception type: {type(errors[1]).__name__}: {errors[1]}"
            assert errors[1].code == "policy_denied", f"unexpected DeploymentError code: {errors[1].code}: {errors[1]}"
    finally:
        verify_session.close()
