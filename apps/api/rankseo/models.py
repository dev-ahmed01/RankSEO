"""RankSEO domain model.

Tenancy rule: every tenant-owned table carries ``workspace_id`` and, where it
hangs off a site, a tenant-consistent composite foreign key
``(site_id, workspace_id) -> sites(id, workspace_id)`` so a row can never be
re-parented into another tenant.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, UTCDateTime, pk_column, utcnow

# ---------------------------------------------------------------- enumerations
ROLE_OWNER = "owner"
ROLE_EDITOR = "editor"
ROLE_VIEWER = "viewer"
ROLES = (ROLE_OWNER, ROLE_EDITOR, ROLE_VIEWER)
ROLE_RANK = {ROLE_VIEWER: 1, ROLE_EDITOR: 2, ROLE_OWNER: 3}

WORKSPACE_KIND_LIVE = "live"
WORKSPACE_KIND_DEMO = "demo"
WORKSPACE_KIND_AGENCY = "agency"

DATA_SOURCE_GSC_API = "gsc_api"
DATA_SOURCE_GSC_CSV = "gsc_csv"
DATA_SOURCE_FIXTURE = "fixture"
DATA_SOURCES = (DATA_SOURCE_GSC_API, DATA_SOURCE_GSC_CSV, DATA_SOURCE_FIXTURE)

JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_SUCCEEDED = "succeeded"
JOB_FAILED = "failed"
JOB_CANCELLED = "cancelled"
JOB_CANCELLING = "cancelling"
JOB_TERMINAL = (JOB_SUCCEEDED, JOB_FAILED, JOB_CANCELLED)

OPP_NEW = "new"
OPP_REVIEWING = "reviewing"
OPP_ACCEPTED = "accepted"
OPP_DISMISSED = "dismissed"
OPP_DEFERRED = "deferred"
OPP_STATES = (OPP_NEW, OPP_REVIEWING, OPP_ACCEPTED, OPP_DISMISSED, OPP_DEFERRED)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


# ------------------------------------------------------------------- identity
class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = pk_column()
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    email_normalised: Mapped[str] = mapped_column(String(320), nullable=False, unique=True, index=True)
    full_name: Mapped[str | None] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    password_changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)

    memberships: Mapped[list[Membership]] = relationship(back_populates="user", cascade="all, delete-orphan")


class UserSession(Base):
    """Server-side session. Only a hash of the token is persisted."""

    __tablename__ = "user_sessions"

    id: Mapped[str] = pk_column()
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    user_agent: Mapped[str | None] = mapped_column(String(300))
    ip_hash: Mapped[str | None] = mapped_column(String(64))

    user: Mapped[User] = relationship()


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    __table_args__ = (Index("ix_login_attempts_key_at", "attempt_key", "attempted_at"),)

    id: Mapped[str] = pk_column()
    attempt_key: Mapped[str] = mapped_column(String(200), nullable=False)
    email_normalised: Mapped[str | None] = mapped_column(String(320))
    succeeded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ------------------------------------------------------------------- tenancy
class Workspace(Base, TimestampMixin):
    __tablename__ = "workspaces"
    __table_args__ = (CheckConstraint("kind in ('live','demo','agency')", name="kind_valid"),)

    id: Mapped[str] = pk_column()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(10), default=WORKSPACE_KIND_LIVE, nullable=False)
    created_by_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("users.id", ondelete="SET NULL"))
    suspended_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    suspended_reason: Mapped[str | None] = mapped_column(Text)
    suspended_by_id: Mapped[str | None] = mapped_column(String(32))

    memberships: Mapped[list[Membership]] = relationship(back_populates="workspace", cascade="all, delete-orphan")
    sites: Mapped[list[Site]] = relationship(back_populates="workspace", cascade="all, delete-orphan")

    @property
    def is_demo(self) -> bool:
        return self.kind == WORKSPACE_KIND_DEMO


class Membership(Base, TimestampMixin):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_memberships_workspace_id_user_id"),
        CheckConstraint("role in ('owner','editor','viewer')", name="role_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(10), nullable=False)

    workspace: Mapped[Workspace] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")


class Site(Base, TimestampMixin):
    __tablename__ = "sites"
    __table_args__ = (
        # Composite target for tenant-consistent child foreign keys.
        UniqueConstraint("id", "workspace_id", name="uq_sites_id_workspace_id"),
        UniqueConstraint("workspace_id", "property_key", name="uq_sites_workspace_id_property_key"),
        CheckConstraint("property_kind in ('url_prefix','domain')", name="property_kind_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Canonical origin, e.g. https://example.com
    origin: Mapped[str] = mapped_column(String(300), nullable=False)
    # Authorised URL prefix for crawling, e.g. https://example.com/uk/
    url_prefix: Mapped[str] = mapped_column(String(500), nullable=False)
    property_kind: Mapped[str] = mapped_column(String(20), default="url_prefix", nullable=False)
    # Normalised uniqueness key (origin + prefix path)
    property_key: Mapped[str] = mapped_column(String(500), nullable=False)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    verification_method: Mapped[str | None] = mapped_column(String(40))
    authorisation_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_fixture_origin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    crawl_max_pages: Mapped[int | None] = mapped_column(Integer)
    crawl_requests_per_second: Mapped[float | None] = mapped_column(Float)
    gsc_property_id: Mapped[str | None] = mapped_column(String(300))
    default_data_source: Mapped[str | None] = mapped_column(String(20))
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    workspace: Mapped[Workspace] = relationship(back_populates="sites")
    business_profile: Mapped[BusinessProfile | None] = relationship(
        back_populates="site", uselist=False, cascade="all, delete-orphan"
    )


class BusinessProfile(Base, TimestampMixin):
    """Verified business facts. Exclusions here are hard blocks for intelligence."""

    __tablename__ = "business_profiles"
    __table_args__ = (
        UniqueConstraint("site_id", name="uq_business_profiles_site_id"),
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_business_profiles_site_id_workspace_id",
        ),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    business_name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str | None] = mapped_column(String(120))
    locale: Mapped[str] = mapped_column(String(20), default="en-GB", nullable=False)
    brand_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    served_countries: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    served_cities: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    served_services: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    excluded_locations: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    excluded_services: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    synonyms: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    brand_constraints: Mapped[str | None] = mapped_column(Text)
    conversion_goals: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    scoring_settings: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)

    site: Mapped[Site] = relationship(back_populates="business_profile")


class VerificationChallenge(Base, TimestampMixin):
    __tablename__ = "verification_challenges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_verification_challenges_site_id_workspace_id",
        ),
        Index("ix_verification_challenges_site_id_status", "site_id", "status"),
        CheckConstraint("method in ('dns_txt','well_known','google_property')", name="method_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    token: Mapped[str] = mapped_column(String(80), nullable=False)
    expected_value: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class IntegrationConnection(Base, TimestampMixin):
    """A connected external data provider. Refresh tokens are stored encrypted."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("workspace_id", "provider", "external_account", name="uq_integration_connections_wpe"),
        CheckConstraint("status in ('pending','connected','error','revoked','disconnected')", name="status_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    external_account: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    scopes: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text)
    access_token_encrypted: Mapped[str | None] = mapped_column(Text)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    available_properties: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    connected_by_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("users.id", ondelete="SET NULL"))
    connected_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_sync_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class OAuthState(Base):
    __tablename__ = "oauth_states"

    id: Mapped[str] = pk_column()
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    code_verifier: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    session_id: Mapped[str] = mapped_column(String(32), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False)
    redirect_to: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


# ------------------------------------------------------------ jobs and audit
class JobRun(Base):
    __tablename__ = "job_runs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_job_runs_idempotency_key"),
        Index("ix_job_runs_status_queued_at", "status", "queued_at"),
        Index("ix_job_runs_workspace_id_site_id_kind", "workspace_id", "site_id", "kind"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[str | None] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=JOB_QUEUED, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    progress_message: Mapped[str | None] = mapped_column(String(300))
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    locked_by: Mapped[str | None] = mapped_column(String(80))
    locked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    queued_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    run_after: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by_id: Mapped[str | None] = mapped_column(String(32))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_workspace_id_created_at", "workspace_id", "created_at"),
        Index("ix_audit_events_workspace_id_action", "workspace_id", "action"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str | None] = mapped_column(String(32), index=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(32))
    actor_email: Mapped[str | None] = mapped_column(String(320))
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(60))
    target_id: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str | None] = mapped_column(String(500))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ------------------------------------------------------------------- crawling
class CrawlRun(Base):
    __tablename__ = "crawl_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_crawl_runs_site_id_workspace_id",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_crawl_runs_id_workspace_id"),
        Index("ix_crawl_runs_site_id_started_at", "site_id", "started_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    job_run_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20), default=JOB_QUEUED, nullable=False)
    trigger: Mapped[str] = mapped_column(String(30), default="manual", nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, default=1000, nullable=False)
    max_depth: Mapped[int] = mapped_column(Integer, default=6, nullable=False)
    requests_per_second: Mapped[float] = mapped_column(Float, default=2.0, nullable=False)
    robots_respected: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    pages_discovered: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    pages_blocked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issues_summary: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    data_source: Mapped[str] = mapped_column(String(20), default="live_crawl", nullable=False)


class Page(Base, TimestampMixin):
    """Current page inventory (one row per normalised URL per site)."""

    __tablename__ = "pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_pages_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "url", name="uq_pages_site_id_url"),
        UniqueConstraint("id", "workspace_id", name="uq_pages_id_workspace_id"),
        Index("ix_pages_site_id_status_code", "site_id", "status_code"),
        Index("ix_pages_site_id_last_crawled_at", "site_id", "last_crawled_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    url_path: Mapped[str] = mapped_column(String(1024), nullable=False, default="/")
    final_url: Mapped[str | None] = mapped_column(String(2048))
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    last_crawled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_crawl_run_id: Mapped[str | None] = mapped_column(String(32))
    discovered_via: Mapped[str | None] = mapped_column(String(30))
    depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_time_ms: Mapped[int | None] = mapped_column(Integer)
    content_type: Mapped[str | None] = mapped_column(String(120))
    title: Mapped[str | None] = mapped_column(String(1000))
    meta_description: Mapped[str | None] = mapped_column(Text)
    h1: Mapped[str | None] = mapped_column(String(1000))
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    robots_meta: Mapped[str | None] = mapped_column(String(300))
    x_robots_tag: Mapped[str | None] = mapped_column(String(300))
    word_count: Mapped[int | None] = mapped_column(Integer)
    content_fingerprint: Mapped[str | None] = mapped_column(String(64), index=True)
    internal_link_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    inbound_internal_links: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    has_json_ld: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    json_ld_valid: Mapped[bool | None] = mapped_column(Boolean)
    json_ld_types: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    hreflang: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    headings: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    visible_text_excerpt: Mapped[str | None] = mapped_column(Text)
    # crawl_eligible: our crawler was allowed to fetch it (robots + scope)
    crawl_eligible: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    crawl_block_reason: Mapped[str | None] = mapped_column(String(120))
    # inferred_indexable: derived from status/canonical/robots, NOT Google truth
    inferred_indexable: Mapped[bool | None] = mapped_column(Boolean)
    indexability_reasons: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    # google_index_status: only ever set from an authoritative Google source
    google_index_status: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    google_index_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    is_canonical_self: Mapped[bool | None] = mapped_column(Boolean)
    issues: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    redirect_chain: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    data_source: Mapped[str] = mapped_column(String(20), default="live_crawl", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Added in Batch 3 (Phase 7) for the technical audit engine's
    # performance/accessibility rules; backward compatible (nullable,
    # existing rows simply have no value until next recrawl).
    html_byte_size: Mapped[int | None] = mapped_column(Integer)
    images_missing_alt_count: Mapped[int | None] = mapped_column(Integer)
    mixed_content_count: Mapped[int | None] = mapped_column(Integer)


class PageSnapshot(Base):
    """Immutable per-crawl observation of a page."""

    __tablename__ = "page_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_page_snapshots_page_id_workspace_id",
        ),
        UniqueConstraint("page_id", "crawl_run_id", name="uq_page_snapshots_page_id_crawl_run_id"),
        Index("ix_page_snapshots_page_id_captured_at", "page_id", "captured_at"),
        Index("ix_page_snapshots_crawl_run_id", "crawl_run_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    crawl_run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_time_ms: Mapped[int | None] = mapped_column(Integer)
    final_url: Mapped[str | None] = mapped_column(String(2048))
    title: Mapped[str | None] = mapped_column(String(1000))
    meta_description: Mapped[str | None] = mapped_column(Text)
    h1: Mapped[str | None] = mapped_column(String(1000))
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    robots_meta: Mapped[str | None] = mapped_column(String(300))
    x_robots_tag: Mapped[str | None] = mapped_column(String(300))
    word_count: Mapped[int | None] = mapped_column(Integer)
    content_fingerprint: Mapped[str | None] = mapped_column(String(64))
    headings: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    hreflang: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    json_ld_types: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    json_ld_valid: Mapped[bool | None] = mapped_column(Boolean)
    issues: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    redirect_chain: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    inferred_indexable: Mapped[bool | None] = mapped_column(Boolean)
    indexability_reasons: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    visible_text_excerpt: Mapped[str | None] = mapped_column(Text)
    data_source: Mapped[str] = mapped_column(String(20), default="live_crawl", nullable=False)
    html_byte_size: Mapped[int | None] = mapped_column(Integer)
    images_missing_alt_count: Mapped[int | None] = mapped_column(Integer)
    mixed_content_count: Mapped[int | None] = mapped_column(Integer)


class PageLink(Base):
    __tablename__ = "page_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["from_page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_page_links_from_page_id_workspace_id",
        ),
        UniqueConstraint("crawl_run_id", "from_page_id", "to_url", name="uq_page_links_run_from_to"),
        Index("ix_page_links_site_id_to_url", "site_id", "to_url"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    crawl_run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    from_page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    to_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    to_page_id: Mapped[str | None] = mapped_column(String(32))
    anchor_text: Mapped[str | None] = mapped_column(String(500))
    rel: Mapped[str | None] = mapped_column(String(120))
    is_internal: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# --------------------------------------------------------- search performance
class SearchImport(Base):
    """Provenance record for every ingestion (API sync, CSV import or fixture)."""

    __tablename__ = "search_imports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_search_imports_site_id_workspace_id",
        ),
        Index("ix_search_imports_site_id_created_at", "site_id", "created_at"),
        CheckConstraint("source in ('gsc_api','gsc_csv','fixture')", name="source_valid"),
        CheckConstraint("grain in ('site_daily','page_daily','page_query_daily','aggregate_period')", name="grain_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    grain: Mapped[str] = mapped_column(String(30), nullable=False)
    property_id: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    filename: Mapped[str | None] = mapped_column(String(300))
    file_bytes: Mapped[int | None] = mapped_column(Integer)
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    rows_received: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_accepted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_rejected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rows_duplicate: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejection_report: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    coverage_notes: Mapped[str | None] = mapped_column(Text)
    is_aggregate_period: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class SearchSiteDaily(Base):
    __tablename__ = "search_site_daily"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_search_site_daily_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "date", "source", name="uq_search_site_daily_site_date_source"),
        Index("ix_search_site_daily_site_id_date", "site_id", "date"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sum_top_position: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(32))
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


class SearchPageDaily(Base):
    __tablename__ = "search_page_daily"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_search_page_daily_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "date", "page_url_hash", "source", name="uq_search_page_daily_key"),
        Index("ix_search_page_daily_site_id_date", "site_id", "date"),
        Index("ix_search_page_daily_site_id_page_url_hash_date", "site_id", "page_url_hash", "date"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    page_url_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    page_id: Mapped[str | None] = mapped_column(String(32), index=True)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sum_top_position: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(32))
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


class SearchPageQueryDaily(Base):
    __tablename__ = "search_page_query_daily"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_search_page_query_daily_site_id_workspace_id",
        ),
        UniqueConstraint(
            "site_id", "date", "page_url_hash", "query_hash", "device", "country", "source",
            name="uq_search_page_query_daily_key",
        ),
        Index("ix_search_page_query_daily_site_id_date", "site_id", "date"),
        Index("ix_search_page_query_daily_site_id_query_hash_date", "site_id", "query_hash", "date"),
        Index("ix_search_page_query_daily_site_id_page_url_hash_date", "site_id", "page_url_hash", "date"),
        Index("ix_search_page_query_daily_site_id_impressions", "site_id", "impressions"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    page_url_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    page_id: Mapped[str | None] = mapped_column(String(32))
    query: Mapped[str] = mapped_column(String(600), nullable=False)
    query_normalised: Mapped[str] = mapped_column(String(600), nullable=False)
    query_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    device: Mapped[str] = mapped_column(String(16), default="all", nullable=False)
    country: Mapped[str] = mapped_column(String(8), default="all", nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sum_top_position: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(32))
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


class SearchAggregatePeriod(Base):
    """Aggregate-period CSV exports. Never treated as daily observations."""

    __tablename__ = "search_aggregate_period"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_search_aggregate_period_site_id_workspace_id",
        ),
        UniqueConstraint(
            "site_id", "period_start", "period_end", "dimension", "dimension_value_hash", "source",
            name="uq_search_aggregate_period_key",
        ),
        Index("ix_search_aggregate_period_site_id_dimension", "site_id", "dimension"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    dimension: Mapped[str] = mapped_column(String(20), nullable=False)  # query | page | country | device
    dimension_value: Mapped[str] = mapped_column(String(2048), nullable=False)
    dimension_value_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ctr: Mapped[float | None] = mapped_column(Float)
    position: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class SyncWatermark(Base):
    """Per-site ingestion watermark for idempotent daily sync."""

    __tablename__ = "sync_watermarks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_sync_watermarks_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "source", name="uq_sync_watermarks_site_id_source"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    earliest_date: Mapped[date | None] = mapped_column(Date)
    latest_date: Mapped[date | None] = mapped_column(Date)
    final_through_date: Mapped[date | None] = mapped_column(Date)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    dates_pending: Mapped[list[str]] = mapped_column(default=list, nullable=False)


# -------------------------------------------------------------- intelligence
class QueryCluster(Base, TimestampMixin):
    __tablename__ = "query_clusters"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_query_clusters_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "cluster_key", name="uq_query_clusters_site_id_cluster_key"),
        UniqueConstraint("id", "workspace_id", name="uq_query_clusters_id_workspace_id"),
        Index("ix_query_clusters_site_id_impressions", "site_id", "impressions"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    cluster_key: Mapped[str] = mapped_column(String(300), nullable=False)
    label: Mapped[str] = mapped_column(String(300), nullable=False)
    locale: Mapped[str] = mapped_column(String(20), default="en-GB", nullable=False)
    head_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    intent: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    intent_confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    is_branded: Mapped[bool | None] = mapped_column(Boolean)
    geo_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    service_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    query_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ctr: Mapped[float | None] = mapped_column(Float)
    avg_position: Mapped[float | None] = mapped_column(Float)
    window_start: Mapped[date | None] = mapped_column(Date)
    window_end: Mapped[date | None] = mapped_column(Date)
    is_excluded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    exclusion_reasons: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    manual_override: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    data_source: Mapped[str] = mapped_column(String(20), default=DATA_SOURCE_GSC_API, nullable=False)


class ClusterMember(Base):
    __tablename__ = "cluster_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["cluster_id", "workspace_id"], ["query_clusters.id", "query_clusters.workspace_id"],
            ondelete="CASCADE", name="fk_cluster_members_cluster_id_workspace_id",
        ),
        UniqueConstraint("cluster_id", "query_hash", name="uq_cluster_members_cluster_id_query_hash"),
        Index("ix_cluster_members_site_id_query_hash", "site_id", "query_hash"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    cluster_id: Mapped[str] = mapped_column(String(32), nullable=False)
    query: Mapped[str] = mapped_column(String(600), nullable=False)
    query_normalised: Mapped[str] = mapped_column(String(600), nullable=False)
    query_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    similarity: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sum_top_position: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    assignment: Mapped[str] = mapped_column(String(20), default="auto", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class OpportunityRun(Base):
    __tablename__ = "opportunity_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_opportunity_runs_site_id_workspace_id",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_opportunity_runs_id_workspace_id"),
        Index("ix_opportunity_runs_site_id_started_at", "site_id", "started_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    job_run_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20), default=JOB_RUNNING, nullable=False)
    trigger: Mapped[str] = mapped_column(String(30), default="manual", nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    weights: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    current_window_start: Mapped[date | None] = mapped_column(Date)
    current_window_end: Mapped[date | None] = mapped_column(Date)
    prior_window_start: Mapped[date | None] = mapped_column(Date)
    prior_window_end: Mapped[date | None] = mapped_column(Date)
    window_days: Mapped[int] = mapped_column(Integer, default=28, nullable=False)
    ctr_baselines: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    clusters_built: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    opportunities_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    opportunities_updated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    opportunities_closed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    excluded_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    data_source: Mapped[str] = mapped_column(String(20), default=DATA_SOURCE_GSC_API, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Opportunity(Base, TimestampMixin):
    __tablename__ = "opportunities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_opportunities_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "dedupe_key", name="uq_opportunities_site_id_dedupe_key"),
        UniqueConstraint("id", "workspace_id", name="uq_opportunities_id_workspace_id"),
        Index("ix_opportunities_site_id_score", "site_id", "score"),
        Index("ix_opportunities_site_id_status_score", "site_id", "status", "score"),
        Index("ix_opportunities_site_id_type", "site_id", "type"),
        CheckConstraint("status in ('new','reviewing','accepted','dismissed','deferred')", name="status_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="opportunity", nullable=False)  # opportunity | diagnosis
    page_id: Mapped[str | None] = mapped_column(String(32))
    page_url: Mapped[str | None] = mapped_column(String(2048))
    cluster_id: Mapped[str | None] = mapped_column(String(32))
    cluster_label: Mapped[str | None] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    recommended_action: Mapped[str] = mapped_column(String(40), nullable=False)
    recommendation_detail: Mapped[str | None] = mapped_column(Text)
    reason_codes: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    score: Mapped[float | None] = mapped_column(Float)
    score_display: Mapped[int | None] = mapped_column(Integer)
    score_components: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    is_provisional: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # 32, not 20: "insufficient_evidence" (21 chars) is a real value this
    # same confidence vocabulary uses elsewhere (ExperimentEvaluation,
    # LearningRecord) - confirmed by actually inserting it on real
    # PostgreSQL and getting StringDataRightTruncation, which SQLite
    # never enforces at all, masking this for every SQLite-based test.
    confidence: Mapped[str] = mapped_column(String(32), default="medium", nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ctr: Mapped[float | None] = mapped_column(Float)
    avg_position: Mapped[float | None] = mapped_column(Float)
    baseline_ctr: Mapped[float | None] = mapped_column(Float)
    baseline_sample: Mapped[int | None] = mapped_column(Integer)
    incremental_clicks_estimate: Mapped[float | None] = mapped_column(Float)
    trend_change_pct: Mapped[float | None] = mapped_column(Float)
    requires_review: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_excluded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    exclusion_reasons: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=OPP_NEW, nullable=False)
    status_note: Mapped[str | None] = mapped_column(Text)
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status_changed_by_id: Mapped[str | None] = mapped_column(String(32))
    owner_user_id: Mapped[str | None] = mapped_column(String(32))
    dismissed_score: Mapped[float | None] = mapped_column(Float)
    reopen_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    first_seen_run_id: Mapped[str | None] = mapped_column(String(32))
    last_run_id: Mapped[str | None] = mapped_column(String(32))
    last_evaluated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    rule_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    window_start: Mapped[date | None] = mapped_column(Date)
    window_end: Mapped[date | None] = mapped_column(Date)
    data_source: Mapped[str] = mapped_column(String(20), default=DATA_SOURCE_GSC_API, nullable=False)


class OpportunityEvidence(Base):
    __tablename__ = "opportunity_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["opportunity_id", "workspace_id"], ["opportunities.id", "opportunities.workspace_id"],
            ondelete="CASCADE", name="fk_opportunity_evidence_opportunity_id_workspace_id",
        ),
        Index("ix_opportunity_evidence_opportunity_id_kind", "opportunity_id", "kind"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    opportunity_id: Mapped[str] = mapped_column(String(32), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    observed_from: Mapped[date | None] = mapped_column(Date)
    observed_to: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class ExcludedQueryLog(Base):
    """Queries rejected by hard business exclusions, kept for the exclusion report."""

    __tablename__ = "excluded_query_log"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_excluded_query_log_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "run_id", "query_hash", name="uq_excluded_query_log_key"),
        Index("ix_excluded_query_log_site_id_impressions", "site_id", "impressions"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    query: Mapped[str] = mapped_column(String(600), nullable=False)
    query_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    cluster_label: Mapped[str | None] = mapped_column(String(300))
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    matched_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ===========================================================================
# Batch 2 — Phase 4: adaptive SEO metadata engine
#
# Reuses Phase 2/3 data as evidence (Page, PageSnapshot, QueryCluster,
# SearchPageQueryDaily, BusinessProfile, Opportunity) rather than duplicating
# ingestion. See rankseo/optimisation/ for the logic; docs/METADATA_ENGINE.md
# for the full design.
# ===========================================================================

RECOMMENDATION_DETECTED = "detected"
RECOMMENDATION_CANDIDATE_GENERATED = "candidate_generated"
RECOMMENDATION_VALIDATED = "validated"
RECOMMENDATION_UNDER_REVIEW = "under_review"
RECOMMENDATION_APPROVED = "approved"
RECOMMENDATION_SCHEDULED = "scheduled"
RECOMMENDATION_PUBLISHED = "published"
RECOMMENDATION_MEASURING = "measuring"
RECOMMENDATION_RETAINED = "retained"
RECOMMENDATION_ROLLBACK = "rollback"
RECOMMENDATION_REJECTED = "rejected"
RECOMMENDATION_CANCELLED = "cancelled"
RECOMMENDATION_FAILED = "failed"
RECOMMENDATION_SUPERSEDED = "superseded"
RECOMMENDATION_STATES = (
    RECOMMENDATION_DETECTED, RECOMMENDATION_CANDIDATE_GENERATED, RECOMMENDATION_VALIDATED,
    RECOMMENDATION_UNDER_REVIEW, RECOMMENDATION_APPROVED, RECOMMENDATION_SCHEDULED,
    RECOMMENDATION_PUBLISHED, RECOMMENDATION_MEASURING, RECOMMENDATION_RETAINED,
    RECOMMENDATION_ROLLBACK, RECOMMENDATION_REJECTED, RECOMMENDATION_CANCELLED,
    RECOMMENDATION_FAILED, RECOMMENDATION_SUPERSEDED,
)
# States a recommendation can still move out of; everything else is terminal.
RECOMMENDATION_NON_TERMINAL = (
    RECOMMENDATION_DETECTED, RECOMMENDATION_CANDIDATE_GENERATED, RECOMMENDATION_VALIDATED,
    RECOMMENDATION_UNDER_REVIEW, RECOMMENDATION_APPROVED, RECOMMENDATION_SCHEDULED,
    RECOMMENDATION_PUBLISHED, RECOMMENDATION_MEASURING,
)

CANDIDATE_GENERATED = "generated"
CANDIDATE_REJECTED = "rejected"
CANDIDATE_SUPERSEDED = "superseded"
CANDIDATE_SELECTED = "selected"
CANDIDATE_STATUSES = (CANDIDATE_GENERATED, CANDIDATE_REJECTED, CANDIDATE_SUPERSEDED, CANDIDATE_SELECTED)


class PageIntelligenceProfile(Base, TimestampMixin):
    """Cached, computed snapshot — a read-through cache over Phase 2/3 data,
    never an independent source of truth. Rebuilt entirely from Page,
    PageSnapshot, QueryCluster, SearchPageQueryDaily and BusinessProfile by
    ``optimisation/profile.py::build_profile``. ``evidence_through`` records
    the freshest underlying timestamp so staleness is visible rather than
    silently assumed current.
    """

    __tablename__ = "page_intelligence_profiles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_page_intelligence_profiles_page_id_workspace_id",
        ),
        UniqueConstraint("page_id", name="uq_page_intelligence_profiles_page_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    page_category: Mapped[str] = mapped_column(String(40), default="other", nullable=False)
    primary_intent: Mapped[str | None] = mapped_column(String(20))
    primary_intent_confidence: Mapped[float | None] = mapped_column(Float)
    secondary_intents: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    cluster_ids: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    cluster_labels: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    clicks_28d: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions_28d: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ctr_28d: Mapped[float | None] = mapped_column(Float)
    avg_position_28d: Mapped[float | None] = mapped_column(Float)
    business_relevance: Mapped[float | None] = mapped_column(Float)
    business_name: Mapped[str | None] = mapped_column(String(200))
    business_category: Mapped[str | None] = mapped_column(String(120))
    served_locations: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    excluded_locations: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    served_services: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    excluded_services: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    brand_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    brand_constraints: Mapped[str | None] = mapped_column(Text)
    verified_facts: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    optimisation_status: Mapped[str] = mapped_column(String(20), default="none", nullable=False)
    previous_metadata_version_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    previous_outcomes: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    is_eligible: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ineligibility_reasons: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    evidence_through: Mapped[datetime | None] = mapped_column(UTCDateTime)
    evidence_sources: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class MetadataScoringVersion(Base, TimestampMixin):
    """Versioned registry of global metadata-quality scoring rulesets.

    Mirrors how Phase 3 scoring is versioned (``Settings.scoring_rule_version``
    plus per-site overrides in ``business_profiles.scoring_settings``): this
    table is the changelog of global rulesets, while a site's live overrides
    live in ``business_profiles.scoring_settings['metadata_weights'/'metadata_thresholds']``.
    """

    __tablename__ = "metadata_scoring_versions"
    __table_args__ = (UniqueConstraint("rule_version", name="uq_metadata_scoring_versions_rule_version"),)

    id: Mapped[str] = pk_column()
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    weights: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    thresholds: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)


class MetadataCandidate(Base, TimestampMixin):
    """One generated title/description variation for one page."""

    __tablename__ = "metadata_candidates"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_metadata_candidates_page_id_workspace_id",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_metadata_candidates_id_workspace_id"),
        Index("ix_metadata_candidates_site_id_page_id", "site_id", "page_id"),
        Index("ix_metadata_candidates_site_id_status", "site_id", "status"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    opportunity_id: Mapped[str | None] = mapped_column(String(32))
    cluster_id: Mapped[str | None] = mapped_column(String(32))
    generation_job_id: Mapped[str | None] = mapped_column(String(32))
    strategy: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(String(600), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    score: Mapped[float | None] = mapped_column(Float)
    score_display: Mapped[int | None] = mapped_column(Integer)
    score_components: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    # 32, not 20: "insufficient_evidence" (21 chars) is a real value this
    # same confidence vocabulary uses elsewhere (ExperimentEvaluation,
    # LearningRecord) - confirmed by actually inserting it on real
    # PostgreSQL and getting StringDataRightTruncation, which SQLite
    # never enforces at all, masking this for every SQLite-based test.
    confidence: Mapped[str] = mapped_column(String(32), default="medium", nullable=False)
    hard_failures: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    warnings: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=CANDIDATE_GENERATED, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    content_fingerprint: Mapped[str] = mapped_column(String(40), nullable=False)
    title_pixel_width_estimate: Mapped[int | None] = mapped_column(Integer)
    description_pixel_width_estimate: Mapped[int | None] = mapped_column(Integer)


class MetadataCandidateValidation(Base):
    """One validation-rule outcome for one candidate. Explains the score and
    the hard-failure list field-by-field, for the editor's warning list."""

    __tablename__ = "metadata_candidate_validations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["candidate_id", "workspace_id"], ["metadata_candidates.id", "metadata_candidates.workspace_id"],
            ondelete="CASCADE", name="fk_metadata_candidate_validations_candidate_id_workspace_id",
        ),
        Index("ix_metadata_candidate_validations_candidate_id", "candidate_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    candidate_id: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_code: Mapped[str] = mapped_column(String(60), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)  # hard_failure | warning | info
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class OptimisationRecommendation(Base, TimestampMixin):
    """The reviewable unit: an accepted Phase 3 opportunity transformed into
    an actionable metadata change, carrying the full Detected -> ... ->
    Retained/Rollback lifecycle. Dedupe (one active recommendation per page)
    is enforced at the application layer, not a DB constraint — see
    docs/METADATA_ENGINE.md for why a portable partial-unique-index was not
    used."""

    __tablename__ = "optimisation_recommendations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_optimisation_recommendations_page_id_workspace_id",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_optimisation_recommendations_id_workspace_id"),
        Index("ix_optimisation_recommendations_site_id_status", "site_id", "status"),
        Index("ix_optimisation_recommendations_site_id_page_id", "site_id", "page_id"),
        CheckConstraint(
            "status in ('detected','candidate_generated','validated','under_review','approved',"
            "'scheduled','published','measuring','retained','rollback','rejected','cancelled',"
            "'failed','superseded')",
            name="status_valid",
        ),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    opportunity_id: Mapped[str | None] = mapped_column(String(32))
    cluster_id: Mapped[str | None] = mapped_column(String(32))
    selected_candidate_id: Mapped[str | None] = mapped_column(String(32))
    alternative_candidate_ids: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    existing_title: Mapped[str | None] = mapped_column(String(300))
    existing_description: Mapped[str | None] = mapped_column(String(600))
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    business_relevance: Mapped[float | None] = mapped_column(Float)
    expected_opportunity: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    supporting_data: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    quality_score: Mapped[float | None] = mapped_column(Float)
    risk_assessment: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    recommended_duration_days: Mapped[int] = mapped_column(Integer, default=28, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=RECOMMENDATION_DETECTED, nullable=False)
    status_note: Mapped[str | None] = mapped_column(Text)
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status_changed_by_id: Mapped[str | None] = mapped_column(String(32))
    revalidated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revalidation_passed: Mapped[bool | None] = mapped_column(Boolean)
    deployment_version_id: Mapped[str | None] = mapped_column(String(32))
    experiment_id: Mapped[str | None] = mapped_column(String(32))
    rule_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    generation_job_id: Mapped[str | None] = mapped_column(String(32))
    scheduled_for: Mapped[datetime | None] = mapped_column(UTCDateTime)


class OptimisationApproval(Base):
    """Structured, per-recommendation state-transition history — the data the
    Approval Queue reads. Distinct from the workspace-wide ``audit_events``,
    which also records this action but is not convenient to query per
    recommendation only."""

    __tablename__ = "optimisation_approvals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["recommendation_id", "workspace_id"],
            ["optimisation_recommendations.id", "optimisation_recommendations.workspace_id"],
            ondelete="CASCADE", name="fk_optimisation_approvals_recommendation_id_workspace_id",
        ),
        Index("ix_optimisation_approvals_recommendation_id", "recommendation_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    recommendation_id: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(20), nullable=False)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ===========================================================================
# Batch 2 — Phase 5: embedded website optimisation connector
#
# Read-only for Batch 1/2: nothing in this phase writes to a customer's
# website. The connector *pulls* a signed manifest; RankSEO never pushes code
# or markup to a customer server. See docs/PUBLISHING_SECURITY.md.
# ===========================================================================

CONNECTOR_FRAMEWORK_NEXTJS = "nextjs"
CONNECTOR_FRAMEWORK_NODE_SSR = "node_ssr"
CONNECTOR_FRAMEWORK_CUSTOM_CMS = "custom_cms"
CONNECTOR_FRAMEWORKS = (CONNECTOR_FRAMEWORK_NEXTJS, CONNECTOR_FRAMEWORK_NODE_SSR, CONNECTOR_FRAMEWORK_CUSTOM_CMS)

CONNECTOR_STATUS_PENDING = "pending"
CONNECTOR_STATUS_CONNECTED = "connected"
CONNECTOR_STATUS_ERROR = "error"
CONNECTOR_STATUS_DISABLED = "disabled"

# Three scoped credential capabilities, exactly separated per the build
# contract ("Separate read permissions, heartbeat permissions and publishing
# permissions"). The connector never publishes anything itself — it pulls a
# manifest (manifest_read) and acknowledges having applied one
# (ack_write) — so "publishing permission" here means "may acknowledge a
# deployment", the narrowest write a connector ever performs. The actual
# decision to publish is RankSEO's own policy engine, never the connector.
CREDENTIAL_SCOPE_MANIFEST_READ = "manifest_read"
CREDENTIAL_SCOPE_HEARTBEAT_WRITE = "heartbeat_write"
CREDENTIAL_SCOPE_ACK_WRITE = "ack_write"
CREDENTIAL_SCOPES = (CREDENTIAL_SCOPE_MANIFEST_READ, CREDENTIAL_SCOPE_HEARTBEAT_WRITE, CREDENTIAL_SCOPE_ACK_WRITE)

POLICY_MONITOR_ONLY = "monitor_only"
POLICY_APPROVAL_REQUIRED = "approval_required"
POLICY_AUTOMATED = "policy_based_automation"
POLICY_MODES = (POLICY_MONITOR_ONLY, POLICY_APPROVAL_REQUIRED, POLICY_AUTOMATED)

VERSION_PENDING = "pending"
VERSION_PUBLISHED = "published"
VERSION_ACKNOWLEDGED = "acknowledged"
VERSION_VERIFIED = "verified"
VERSION_ROLLED_BACK = "rolled_back"
VERSION_FAILED = "failed"
VERSION_STATES = (
    VERSION_PENDING, VERSION_PUBLISHED, VERSION_ACKNOWLEDGED, VERSION_VERIFIED,
    VERSION_ROLLED_BACK, VERSION_FAILED,
)

DEFAULT_PROTECTED_PATH_PATTERNS = (
    "/legal*", "/privacy*", "/terms*", "/checkout*", "/payment*", "/billing*",
    "/login*", "/signin*", "/signup*", "/register*", "/account*", "/admin*", "/api/*",
)


class ConnectorInstallation(Base, TimestampMixin):
    """One per verified site. Holds the Ed25519 keypair used to sign every
    manifest for that site; the private key is Fernet-encrypted at rest and
    never leaves the server (see ``publish/signing.py``)."""

    __tablename__ = "connector_installations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_connector_installations_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", name="uq_connector_installations_site_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    framework: Mapped[str] = mapped_column(String(20), default=CONNECTOR_FRAMEWORK_NEXTJS, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=CONNECTOR_STATUS_PENDING, nullable=False)
    publishing_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    signing_public_key: Mapped[str] = mapped_column(Text, nullable=False)
    signing_private_key_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    signing_key_created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    signing_key_rotated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    current_manifest_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_heartbeat_payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    last_sync_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    emergency_freeze: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    installed_by_id: Mapped[str | None] = mapped_column(String(32))


class ConnectorCredential(Base, TimestampMixin):
    """A scoped bearer credential. Only ``token_hash`` is stored — the raw
    token is shown exactly once, at creation, exactly like a session token."""

    __tablename__ = "connector_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_connector_credentials_site_id_workspace_id",
        ),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by_id: Mapped[str | None] = mapped_column(String(32))
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class PublishingPolicy(Base, TimestampMixin):
    """One per site. ``mode`` defaults to monitor-only for every new site —
    automation is never the default and must be explicitly enabled."""

    __tablename__ = "publishing_policies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_publishing_policies_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", name="uq_publishing_policies_site_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    mode: Mapped[str] = mapped_column(String(30), default=POLICY_MONITOR_ONLY, nullable=False)
    min_quality_score: Mapped[float] = mapped_column(Float, default=75.0, nullable=False)
    min_evidence_confidence: Mapped[str] = mapped_column(String(32), default="medium", nullable=False)
    approved_url_patterns: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    excluded_url_patterns: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    protected_path_patterns: Mapped[list[str]] = mapped_column(
        default=lambda: list(DEFAULT_PROTECTED_PATH_PATTERNS), nullable=False
    )
    max_changes_per_period: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    period_days: Mapped[int] = mapped_column(Integer, default=28, nullable=False)
    min_interval_days_between_changes: Mapped[int] = mapped_column(Integer, default=28, nullable=False)
    experiment_eligible_only: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    emergency_freeze: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_by_id: Mapped[str | None] = mapped_column(String(32))


class DeploymentManifest(Base):
    """The exact signed artifact served to the connector. ``payload`` is
    stored for audit/replay purposes; the canonical bytes that were actually
    signed are re-derived deterministically from it (see
    ``publish/manifests.py::canonical_bytes``), never stored separately, so
    there is only one way to reconstruct what was signed."""

    __tablename__ = "deployment_manifests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_deployment_manifests_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "version_number", name="uq_deployment_manifests_site_version"),
        # Batch 2.1: a database-level backstop for duplicate publish/rollback
        # requests, independent of the application-level row lock in
        # publish/deployment.py — even if two requests somehow reached the
        # insert concurrently, only one can ever hold this key.
        UniqueConstraint("idempotency_key", name="uq_deployment_manifests_idempotency_key"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    created_by_id: Mapped[str | None] = mapped_column(String(32))


class MetadataVersion(Base, TimestampMixin):
    """Per-page version history: exactly what was published, when, and its
    current verification state. ``version_number`` matches the
    ``DeploymentManifest.version_number`` that carried it."""

    __tablename__ = "metadata_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_metadata_versions_page_id_workspace_id",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_metadata_versions_id_workspace_id"),
        Index("ix_metadata_versions_site_id_page_id", "site_id", "page_id"),
        # Batch 2.1: was a plain (non-unique) index; a unique constraint is
        # the database-level backstop against two concurrent publishes ever
        # allocating the same version number for a site, on top of the
        # application-level row lock that should prevent it from happening
        # in the first place.
        UniqueConstraint("site_id", "version_number", name="uq_metadata_versions_site_version"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    page_url_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    recommendation_id: Mapped[str | None] = mapped_column(String(32))
    candidate_id: Mapped[str | None] = mapped_column(String(32))
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_title: Mapped[str | None] = mapped_column(String(300))
    previous_description: Mapped[str | None] = mapped_column(String(600))
    published_title: Mapped[str] = mapped_column(String(300), nullable=False)
    published_description: Mapped[str] = mapped_column(String(600), nullable=False)
    approved_by_id: Mapped[str | None] = mapped_column(String(32))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    deployed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    state: Mapped[str] = mapped_column(String(20), default=VERSION_PENDING, nullable=False)
    experiment_id: Mapped[str | None] = mapped_column(String(32))
    verification_result: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    rolled_back_from_id: Mapped[str | None] = mapped_column(String(32))
    is_rollback: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    google_index_status: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)


class DeploymentEvent(Base):
    """Append-only connector operational log — manifest fetches, heartbeats,
    acknowledgements, errors — kept separate from the workspace-wide
    ``audit_events`` because it is higher-volume and purely per-site."""

    __tablename__ = "deployment_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_deployment_events_site_id_workspace_id",
        ),
        Index("ix_deployment_events_site_id_created_at", "site_id", "created_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    credential_id: Mapped[str | None] = mapped_column(String(32))
    version_number: Mapped[int | None] = mapped_column(Integer)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class DeploymentVerificationResult(Base):
    """Results of RankSEO's own crawl-based check that a published manifest
    actually took effect in the customer's server-rendered HTML — via the
    same SSRF-hardened ``safe_fetch`` the crawler uses, no separate path."""

    __tablename__ = "deployment_verification_results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["metadata_version_id", "workspace_id"],
            ["metadata_versions.id", "metadata_versions.workspace_id"], ondelete="CASCADE",
            name="fk_deployment_verification_results_version_id_workspace_id",
        ),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    metadata_version_id: Mapped[str] = mapped_column(String(32), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    observed_title: Mapped[str | None] = mapped_column(String(300))
    observed_description: Mapped[str | None] = mapped_column(String(600))
    title_matches: Mapped[bool | None] = mapped_column(Boolean)
    description_matches: Mapped[bool | None] = mapped_column(Boolean)
    canonical_unchanged: Mapped[bool | None] = mapped_column(Boolean)
    robots_unchanged: Mapped[bool | None] = mapped_column(Boolean)
    duplicate_or_conflicting: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    issues: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)


# ===========================================================================
# Batch 2 — Phase 6: experimentation and continuous learning
#
# No external statistics package: every test in this module is a plain
# two-proportion z-test implemented in rankseo/experiments/statistics.py.
# No experiment here ever claims a synthetic/simulated result as proof of a
# real-world ranking outcome — see docs/EXPERIMENTATION_ENGINE.md.
# ===========================================================================
EXPERIMENT_TYPE_TITLE = "title"
EXPERIMENT_TYPE_DESCRIPTION = "description"
EXPERIMENT_TYPE_COMBINED = "combined"
EXPERIMENT_TYPE_KEYWORD = "keyword"
EXPERIMENT_TYPE_GEO = "geo"
EXPERIMENT_TYPE_COMMERCIAL_INTENT = "commercial_intent"
EXPERIMENT_TYPE_BENEFIT_LED = "benefit_led"
EXPERIMENT_TYPES = (
    EXPERIMENT_TYPE_TITLE, EXPERIMENT_TYPE_DESCRIPTION, EXPERIMENT_TYPE_COMBINED, EXPERIMENT_TYPE_KEYWORD,
    EXPERIMENT_TYPE_GEO, EXPERIMENT_TYPE_COMMERCIAL_INTENT, EXPERIMENT_TYPE_BENEFIT_LED,
)

MODE_CONTROLLED_GROUP = "controlled_group"
MODE_SINGLE_PAGE_OBSERVATIONAL = "single_page_observational"
EXPERIMENT_MODES = (MODE_CONTROLLED_GROUP, MODE_SINGLE_PAGE_OBSERVATIONAL)

EXPERIMENT_STATUS_MEASURING = "measuring"
EXPERIMENT_STATUS_EVALUATED = "evaluated"
EXPERIMENT_STATUS_CONCLUDED = "concluded"
EXPERIMENT_STATUS_COMPROMISED = "compromised"
EXPERIMENT_STATUS_CANCELLED = "cancelled"
EXPERIMENT_STATUSES = (
    EXPERIMENT_STATUS_MEASURING, EXPERIMENT_STATUS_EVALUATED, EXPERIMENT_STATUS_CONCLUDED,
    EXPERIMENT_STATUS_COMPROMISED, EXPERIMENT_STATUS_CANCELLED,
)

GROUP_ROLE_TREATMENT = "treatment"
GROUP_ROLE_CONTROL = "control"

DECISION_IMPROVED = "improved"
DECISION_DECLINED = "declined"
DECISION_NO_MEANINGFUL_DIFFERENCE = "no_meaningful_difference"
DECISION_INSUFFICIENT_EVIDENCE = "insufficient_evidence"
DECISION_EXPERIMENT_COMPROMISED = "experiment_compromised"
DECISION_CONTINUE_MONITORING = "continue_monitoring"
DECISIONS = (
    DECISION_IMPROVED, DECISION_DECLINED, DECISION_NO_MEANINGFUL_DIFFERENCE, DECISION_INSUFFICIENT_EVIDENCE,
    DECISION_EXPERIMENT_COMPROMISED, DECISION_CONTINUE_MONITORING,
)
# Decisions substantial enough to feed the learning engine. InsufficientEvidence
# and ContinueMonitoring are deliberately excluded: "update preferences only
# from sufficiently supported outcomes."
LEARNING_ELIGIBLE_DECISIONS = (
    DECISION_IMPROVED, DECISION_DECLINED, DECISION_NO_MEANINGFUL_DIFFERENCE, DECISION_EXPERIMENT_COMPROMISED,
)

ACTION_RETAIN = "retain"
ACTION_RESTORE = "restore"
ACTION_EXTEND = "extend"
ACTION_REGENERATE = "regenerate"
ACTION_INVESTIGATE = "investigate"
ACTION_PAUSE = "pause"
ACTIONS = (ACTION_RETAIN, ACTION_RESTORE, ACTION_EXTEND, ACTION_REGENERATE, ACTION_INVESTIGATE, ACTION_PAUSE)

ACTION_STATUS_PENDING = "pending"
ACTION_STATUS_APPLIED = "applied"
ACTION_STATUS_DISMISSED = "dismissed"

LEARNING_DIMENSION_STRATEGY = "strategy"
LEARNING_DIMENSION_PAGE_CATEGORY = "page_category"


class Experiment(Base, TimestampMixin):
    """One measured change to one page: either observed alone
    (single_page_observational) or alongside a matched, untouched control
    group (controlled_group) to net out a site-wide or seasonal trend that
    would otherwise be mistaken for the change's own effect."""

    __tablename__ = "experiments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["page_id", "workspace_id"], ["pages.id", "pages.workspace_id"], ondelete="CASCADE",
            name="fk_experiments_page_id_workspace_id",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_experiments_id_workspace_id"),
        Index("ix_experiments_site_id_status", "site_id", "status"),
        Index("ix_experiments_site_id_page_id", "site_id", "page_id"),
        CheckConstraint("experiment_type in " + str(EXPERIMENT_TYPES), name="experiment_type_valid"),
        CheckConstraint("mode in " + str(EXPERIMENT_MODES), name="experiment_mode_valid"),
        CheckConstraint("status in " + str(EXPERIMENT_STATUSES), name="experiment_status_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    recommendation_id: Mapped[str | None] = mapped_column(String(32))
    metadata_version_id: Mapped[str | None] = mapped_column(String(32))
    experiment_type: Mapped[str] = mapped_column(String(30), nullable=False)
    mode: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=EXPERIMENT_STATUS_MEASURING, nullable=False)
    baseline_start: Mapped[date] = mapped_column(Date, nullable=False)
    baseline_end: Mapped[date] = mapped_column(Date, nullable=False)
    observation_start: Mapped[date] = mapped_column(Date, nullable=False)
    observation_end: Mapped[date] = mapped_column(Date, nullable=False)
    observation_days: Mapped[int] = mapped_column(Integer, default=28, nullable=False)
    created_by_id: Mapped[str | None] = mapped_column(String(32))
    concluded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    consecutive_non_improved_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class ExperimentGroupMember(Base):
    """A page's role (treatment or control) in a controlled_group
    experiment. Control pages must never themselves change during the
    observation window — see contamination.py."""

    __tablename__ = "experiment_group_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["experiment_id", "workspace_id"], ["experiments.id", "experiments.workspace_id"], ondelete="CASCADE",
            name="fk_experiment_group_members_experiment_id_workspace_id",
        ),
        UniqueConstraint("experiment_id", "page_id", name="uq_experiment_group_members_experiment_page"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    experiment_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)


class ExperimentEvaluation(Base):
    """One run of the statistical decision engine for one experiment.
    Re-run on new data or a manual trigger; every run is kept (never
    overwritten) so the decision history is auditable."""

    __tablename__ = "experiment_evaluations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["experiment_id", "workspace_id"], ["experiments.id", "experiments.workspace_id"], ondelete="CASCADE",
            name="fk_experiment_evaluations_experiment_id_workspace_id",
        ),
        Index("ix_experiment_evaluations_experiment_id", "experiment_id"),
        CheckConstraint("decision in " + str(DECISIONS), name="experiment_decision_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    experiment_id: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(30), nullable=False)
    effect_size: Mapped[float | None] = mapped_column(Float)
    z_score: Mapped[float | None] = mapped_column(Float)
    confidence: Mapped[str] = mapped_column(String(32), default="insufficient_evidence", nullable=False)
    contamination_flags: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    proposed_action: Mapped[str | None] = mapped_column(String(20))
    action_status: Mapped[str] = mapped_column(String(20), default=ACTION_STATUS_PENDING, nullable=False)
    action_note: Mapped[str | None] = mapped_column(Text)
    action_applied_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    action_applied_by_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class LearningRecord(Base, TimestampMixin):
    """The per-site knowledge base: deterministic tallies of how a given
    strategy or page category has actually performed on *this* site,
    never transferred across tenants. ``preference_score`` is consulted by
    the Phase 4 generator as a bounded, confidence-gated tie-breaker — see
    ``experiments/learning.py::strategy_ranking_adjustment`` and
    docs/LEARNING_ENGINE.md."""

    __tablename__ = "learning_records"
    __table_args__ = (
        UniqueConstraint("site_id", "dimension_type", "dimension_key", name="uq_learning_records_site_dimension"),
        Index("ix_learning_records_site_id", "site_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    dimension_type: Mapped[str] = mapped_column(String(20), nullable=False)
    dimension_key: Mapped[str] = mapped_column(String(60), nullable=False)
    improved_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    declined_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    no_effect_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    compromised_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    preference_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    confidence: Mapped[str] = mapped_column(String(32), default="insufficient_evidence", nullable=False)


# ===================================================================
# Batch 3 (Phases 7-9): technical SEO, content intelligence, and
# competitor/geographic/AI-search intelligence. See docs/BATCH_3_IMPLEMENTATION.md.
# ===================================================================

# ------------------------------------------------------- Phase 7: technical SEO
TECH_ISSUE_DETECTED = "detected"
TECH_ISSUE_REVIEWED = "reviewed"
TECH_ISSUE_FIX_PROPOSED = "fix_proposed"
TECH_ISSUE_APPROVED = "approved"
TECH_ISSUE_APPLIED = "applied"
TECH_ISSUE_VERIFIED = "verified"
TECH_ISSUE_RESOLVED = "resolved"
TECH_ISSUE_FALSE_POSITIVE = "false_positive"
TECH_ISSUE_ACCEPTED_RISK = "accepted_risk"
TECH_ISSUE_DEFERRED = "deferred"
TECH_ISSUE_FAILED_REMEDIATION = "failed_remediation"
# "reopened" is deliberately not a resting state: a reopen transitions a
# previously-resolved/dismissed issue straight back to TECH_ISSUE_DETECTED
# (reopen_count records that it happened) rather than sitting in its own
# status, so every other piece of code that filters "currently open issues"
# only has to check one thing.
TECH_ISSUE_STATES = (
    TECH_ISSUE_DETECTED, TECH_ISSUE_REVIEWED, TECH_ISSUE_FIX_PROPOSED, TECH_ISSUE_APPROVED,
    TECH_ISSUE_APPLIED, TECH_ISSUE_VERIFIED, TECH_ISSUE_RESOLVED, TECH_ISSUE_FALSE_POSITIVE,
    TECH_ISSUE_ACCEPTED_RISK, TECH_ISSUE_DEFERRED, TECH_ISSUE_FAILED_REMEDIATION,
)
TECH_ISSUE_OPEN_STATES = (
    TECH_ISSUE_DETECTED, TECH_ISSUE_REVIEWED, TECH_ISSUE_FIX_PROPOSED, TECH_ISSUE_APPROVED,
    TECH_ISSUE_APPLIED, TECH_ISSUE_FAILED_REMEDIATION,
)
TECH_SEVERITIES = ("critical", "high", "medium", "low", "info")
TECH_CATEGORIES = (
    "crawling_indexing", "metadata_onpage", "canonical_international",
    "structured_data", "links_architecture", "performance_accessibility",
)


class TechnicalAuditRun(Base):
    __tablename__ = "technical_audit_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_technical_audit_runs_site_id_workspace_id",
        ),
        Index("ix_technical_audit_runs_site_id_started_at", "site_id", "started_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    job_run_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20), default=JOB_RUNNING, nullable=False)
    trigger: Mapped[str] = mapped_column(String(30), default="manual", nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    pages_evaluated: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issues_detected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issues_new: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issues_reopened: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issues_auto_resolved: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class TechnicalIssue(Base, TimestampMixin):
    """A deduplicated, lifecycle-tracked technical finding. One row per
    (site, rule, scope) — ``page_id`` null means a site-wide finding (e.g. a
    sitemap problem); ``affected_page_ids`` carries every page a grouped
    finding (duplicate titles, broken links) touches, so the issue survives
    across crawls as one row with history rather than one row per page.
    """

    __tablename__ = "technical_issues"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_technical_issues_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "dedupe_key", name="uq_technical_issues_site_id_dedupe_key"),
        Index("ix_technical_issues_site_id_status", "site_id", "status"),
        Index("ix_technical_issues_site_id_severity", "site_id", "severity"),
        Index("ix_technical_issues_site_id_rule_id", "site_id", "rule_id"),
        CheckConstraint("severity in ('critical','high','medium','low','info')", name="tech_issue_severity_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(80), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    confidence: Mapped[str] = mapped_column(String(32), default="high", nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    page_id: Mapped[str | None] = mapped_column(String(32))
    page_url: Mapped[str | None] = mapped_column(String(2048))
    affected_page_ids: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    affected_page_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    remediation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    automation_eligible: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    requires_verification: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=TECH_ISSUE_DETECTED, nullable=False)
    status_note: Mapped[str | None] = mapped_column(Text)
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status_changed_by_id: Mapped[str | None] = mapped_column(String(32))
    assigned_user_id: Mapped[str | None] = mapped_column(String(32))
    first_detected_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    last_detected_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reopen_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_audit_run_id: Mapped[str | None] = mapped_column(String(32))


class TechnicalHealthSnapshot(Base):
    __tablename__ = "technical_health_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_technical_health_snapshots_site_id_workspace_id",
        ),
        Index("ix_technical_health_snapshots_site_id_created_at", "site_id", "created_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    audit_run_id: Mapped[str | None] = mapped_column(String(32))
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    overall_score: Mapped[float | None] = mapped_column(Float)
    category_scores: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ------------------------------------------------- Phase 8: content intelligence
# Content decay and cannibalisation deliberately reuse the existing
# Opportunity/OpportunityEvidence tables (type="content_decay", kind=
# "diagnosis") rather than new tables - cannibalisation was already built
# in Phase 3 (TYPE_CANNIBALISATION) and decay fits the same review-required,
# scored-or-not, deduped-by-key shape exactly. ContentGapBrief and
# InternalLinkRecommendation get their own tables because their structured
# fields (missing questions, suggested headings, anchor text, placement)
# have no equivalent on Opportunity.
CONTENT_GAP_STATES = ("new", "reviewing", "drafted", "dismissed")
LINK_RECOMMENDATION_STATES = ("new", "reviewing", "accepted", "dismissed")


class ContentGapBrief(Base, TimestampMixin):
    __tablename__ = "content_gap_briefs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_content_gap_briefs_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "dedupe_key", name="uq_content_gap_briefs_site_id_dedupe_key"),
        Index("ix_content_gap_briefs_site_id_status", "site_id", "status"),
        Index("ix_content_gap_briefs_site_id_priority", "site_id", "priority"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    cluster_id: Mapped[str] = mapped_column(String(32), nullable=False)
    cluster_label: Mapped[str] = mapped_column(String(300), nullable=False)
    intent: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    existing_coverage_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    coverage_score: Mapped[float] = mapped_column(Float, nullable=False)
    missing_terms: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    missing_questions: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    suggested_headings: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    relevant_business_facts: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    suggested_internal_link_page_ids: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    priority: Mapped[float] = mapped_column(Float, nullable=False)
    # 32, not 20: "insufficient_evidence" (21 chars) is a real value this
    # same confidence vocabulary uses elsewhere (ExperimentEvaluation,
    # LearningRecord) - confirmed by actually inserting it on real
    # PostgreSQL and getting StringDataRightTruncation, which SQLite
    # never enforces at all, masking this for every SQLite-based test.
    confidence: Mapped[str] = mapped_column(String(32), default="medium", nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="new", nullable=False)
    status_note: Mapped[str | None] = mapped_column(Text)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    last_evaluated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class InternalLinkRecommendation(Base, TimestampMixin):
    __tablename__ = "internal_link_recommendations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_internal_link_recommendations_site_id_workspace_id",
        ),
        UniqueConstraint(
            "site_id", "source_page_id", "destination_page_id",
            name="uq_internal_link_recommendations_site_source_destination",
        ),
        Index("ix_internal_link_recommendations_site_id_status", "site_id", "status"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source_page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source_page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    destination_page_id: Mapped[str] = mapped_column(String(32), nullable=False)
    destination_page_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    suggested_anchor_text: Mapped[str] = mapped_column(String(300), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    topic_similarity: Mapped[float] = mapped_column(Float, nullable=False)
    business_relevance: Mapped[float] = mapped_column(Float, nullable=False)
    estimated_benefit: Mapped[float] = mapped_column(Float, nullable=False)
    # 32, not 20: "insufficient_evidence" (21 chars) is a real value this
    # same confidence vocabulary uses elsewhere (ExperimentEvaluation,
    # LearningRecord) - confirmed by actually inserting it on real
    # PostgreSQL and getting StringDataRightTruncation, which SQLite
    # never enforces at all, masking this for every SQLite-based test.
    confidence: Mapped[str] = mapped_column(String(32), default="medium", nullable=False)
    existing_link_status: Mapped[str] = mapped_column(String(20), default="none", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="new", nullable=False)
    status_note: Mapped[str | None] = mapped_column(Text)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    last_evaluated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


# ------------------------------------------- Phase 9: competitor/geo/AI search
class CompetitorDomain(Base, TimestampMixin):
    __tablename__ = "competitor_domains"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_competitor_domains_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "domain", name="uq_competitor_domains_site_id_domain"),
        UniqueConstraint("id", "workspace_id", name="uq_competitor_domains_id_workspace_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    domain: Mapped[str] = mapped_column(String(300), nullable=False)
    geographic_markets: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    business_category: Mapped[str | None] = mapped_column(String(120))
    relevant_services: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    monitoring_scope: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    monitoring_frequency: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_monitored_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by_id: Mapped[str | None] = mapped_column(String(32))


class CompetitorPageSnapshot(Base):
    __tablename__ = "competitor_page_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["competitor_id", "workspace_id"], ["competitor_domains.id", "competitor_domains.workspace_id"],
            ondelete="CASCADE", name="fk_competitor_page_snapshots_competitor_id_workspace_id",
        ),
        Index("ix_competitor_page_snapshots_competitor_id_fetched_at", "competitor_id", "fetched_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    competitor_id: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(1000))
    meta_description: Mapped[str | None] = mapped_column(Text)
    headings: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    json_ld_types: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    word_count: Mapped[int | None] = mapped_column(Integer)
    content_fingerprint: Mapped[str | None] = mapped_column(String(64))
    changed_from_previous: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(30), default="competitor_crawl", nullable=False)


class BusinessLocation(Base, TimestampMixin):
    __tablename__ = "business_locations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_business_locations_site_id_workspace_id",
        ),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    address_line1: Mapped[str | None] = mapped_column(String(300))
    address_line2: Mapped[str | None] = mapped_column(String(300))
    city: Mapped[str] = mapped_column(String(120), nullable=False)
    region: Mapped[str | None] = mapped_column(String(120))
    country: Mapped[str] = mapped_column(String(120), nullable=False)
    postal_code: Mapped[str | None] = mapped_column(String(40))
    phone: Mapped[str | None] = mapped_column(String(60))
    is_physical: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    location_page_id: Mapped[str | None] = mapped_column(String(32))


class GeographicEntity(Base):
    """A per-site materialised summary of one place name encountered in
    observed search demand (``QueryCluster.geo_terms``, Phase 3), joined
    against the verified business profile. Recomputed, not accumulated -
    ``sync_geographic_entities`` replaces this site's rows each run."""

    __tablename__ = "geographic_entities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_geographic_entities_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "normalised_name", name="uq_geographic_entities_site_id_normalised_name"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    normalised_name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_served: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_excluded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    observed_impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    observed_clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    has_location_page: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    matched_page_id: Mapped[str | None] = mapped_column(String(32))
    last_evaluated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class LocalSeoAssessment(Base):
    __tablename__ = "local_seo_assessments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_local_seo_assessments_site_id_workspace_id",
        ),
        Index("ix_local_seo_assessments_site_id_created_at", "site_id", "created_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    overall_score: Mapped[float | None] = mapped_column(Float)
    name_consistency_score: Mapped[float | None] = mapped_column(Float)
    address_consistency_score: Mapped[float | None] = mapped_column(Float)
    contact_consistency_score: Mapped[float | None] = mapped_column(Float)
    completeness_score: Mapped[float | None] = mapped_column(Float)
    issues: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class GeoAeoReadinessSnapshot(Base):
    __tablename__ = "geo_aeo_readiness_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_geo_aeo_readiness_snapshots_site_id_workspace_id",
        ),
        Index("ix_geo_aeo_readiness_snapshots_site_id_created_at", "site_id", "created_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    overall_score: Mapped[float | None] = mapped_column(Float)
    component_scores: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    is_provisional: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class AiVisibilityObservation(Base, TimestampMixin):
    """User-supplied only in this batch - CLAUDE.md explicitly forbids
    automatically scraping restricted consumer AI interfaces. An
    ``AUTHORISED_API_SOURCES`` adapter is a documented future extension
    point, not implemented here (see docs/AI_SEARCH_INTELLIGENCE.md)."""

    __tablename__ = "ai_visibility_observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_ai_visibility_observations_site_id_workspace_id",
        ),
        Index("ix_ai_visibility_observations_site_id_observed_date", "site_id", "observed_date"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source_platform: Mapped[str] = mapped_column(String(60), nullable=False)
    query: Mapped[str] = mapped_column(String(600), nullable=False)
    observed_date: Mapped[date] = mapped_column(Date, nullable=False)
    geographic_context: Mapped[str | None] = mapped_column(String(120))
    language: Mapped[str | None] = mapped_column(String(20))
    was_mentioned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    was_cited: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cited_url: Mapped[str | None] = mapped_column(String(2048))
    evidence: Mapped[str | None] = mapped_column(Text)
    limitations: Mapped[str | None] = mapped_column(Text)
    recorded_by_user_id: Mapped[str | None] = mapped_column(String(32))


# ========================================================================
# Batch 4 (Phases 10-12): revenue intelligence, agency platform, billing.
# See docs/BATCH_4_IMPLEMENTATION.md.
# ========================================================================

# ------------------------------------------------- Phase 10: GA4 analytics
# The connection itself reuses IntegrationConnection (provider=
# "google_analytics", Phase 2's existing generic table) - no new table
# needed for OAuth state. These are the new data grains GA4 actually adds.
class Ga4SiteDaily(Base):
    __tablename__ = "ga4_site_daily"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_ga4_site_daily_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "date", "source", name="uq_ga4_site_daily_site_date_source"),
        Index("ix_ga4_site_daily_site_id_date", "site_id", "date"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    organic_sessions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    organic_engaged_sessions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    key_events: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    conversions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    revenue: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(32))
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


class Ga4PageDaily(Base):
    """Organic landing-page performance. ``page_path`` (not full URL,
    matching GA4's own landing-page dimension) is joined to Page via
    ``page_id`` where resolvable - never assumed, only matched."""

    __tablename__ = "ga4_page_daily"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_ga4_page_daily_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "date", "page_path_hash", "source", name="uq_ga4_page_daily_key"),
        Index("ix_ga4_page_daily_site_id_date", "site_id", "date"),
        Index("ix_ga4_page_daily_site_id_page_id", "site_id", "page_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    page_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    page_path_hash: Mapped[str] = mapped_column(String(40), nullable=False)
    page_id: Mapped[str | None] = mapped_column(String(32), index=True)
    organic_sessions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    organic_engaged_sessions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    key_events: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    conversions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    revenue: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    import_id: Mapped[str | None] = mapped_column(String(32))
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


# ------------------------------------------------ Phase 10: conversion intelligence
CONVERSION_TYPES = (
    "enquiry", "contact_form", "whatsapp", "phone", "qualified_lead", "booking", "purchase",
)


class ConversionGoalMapping(Base, TimestampMixin):
    """Maps a raw source event name (a GA4 event name, or a webhook's own
    event-type field) to one of CONVERSION_TYPES and whether it counts as
    a *qualified* conversion - the mechanism that keeps "every WhatsApp
    button click" from being treated as a qualified enquiry: a business
    configures that mapping explicitly, it is never assumed."""

    __tablename__ = "conversion_goal_mappings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_conversion_goal_mappings_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "source_event_name", name="uq_conversion_goal_mappings_site_event"),
        CheckConstraint(f"conversion_type in {CONVERSION_TYPES!r}", name="conversion_type_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    source_event_name: Mapped[str] = mapped_column(String(120), nullable=False)
    conversion_type: Mapped[str] = mapped_column(String(20), nullable=False)
    is_qualified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    typical_value: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))


class ConversionEvent(Base):
    """One real conversion occurrence. ``external_id`` + the unique
    constraint below is the dedup/idempotency mechanism - the same GA4
    event or webhook delivery replayed twice never creates a second row."""

    __tablename__ = "conversion_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_conversion_events_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", "source", "external_id", name="uq_conversion_events_site_source_external_id"),
        Index("ix_conversion_events_site_id_occurred_at", "site_id", "occurred_at"),
        Index("ix_conversion_events_site_id_page_id", "site_id", "page_id"),
        CheckConstraint(f"conversion_type in {CONVERSION_TYPES!r}", name="conversion_event_type_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(300), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    conversion_type: Mapped[str] = mapped_column(String(20), nullable=False)
    is_qualified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    page_url: Mapped[str | None] = mapped_column(String(2048))
    page_id: Mapped[str | None] = mapped_column(String(32))
    value: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(8))
    raw_payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)


class SeoCostEntry(Base, TimestampMixin):
    __tablename__ = "seo_cost_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_seo_cost_entries_site_id_workspace_id",
        ),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[str | None] = mapped_column(String(32))


FORECAST_SCENARIOS = ("conservative", "baseline", "optimistic")


class RevenueForecastSnapshot(Base):
    """One scenario-set of transparent, assumption-labelled projections.
    Never a single point estimate - CLAUDE.md requires conservative/
    baseline/optimistic scenarios, editable assumptions, and explicit
    confidence, never a guarantee."""

    __tablename__ = "revenue_forecast_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_revenue_forecast_snapshots_site_id_workspace_id",
        ),
        Index("ix_revenue_forecast_snapshots_site_id_created_at", "site_id", "created_at"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    is_provisional: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    coverage: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    scenarios: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    assumptions: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    rule_version: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    created_by_id: Mapped[str | None] = mapped_column(String(32))


class ConversionWebhookSecret(Base, TimestampMixin):
    """One HMAC signing secret per site, for an authenticated CRM/webhook
    conversion feed. Encrypted at rest (needs to be decryptable to verify
    an HMAC, unlike a bearer token, which can stay hash-only)."""

    __tablename__ = "conversion_webhook_secrets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_conversion_webhook_secrets_site_id_workspace_id",
        ),
        UniqueConstraint("site_id", name="uq_conversion_webhook_secrets_site_id"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by_id: Mapped[str | None] = mapped_column(String(32))


# ------------------------------------------------------ Phase 11: agency platform
# Deliberately NOT a new tenancy model. A user already belongs to multiple
# workspaces via ordinary Membership rows (one per workspace, Phase 1) -
# that is what actually grants or withholds data access, and it is
# unchanged by any of this. AgencyClientLink is bookkeeping only: which
# client workspaces does this agency workspace track for its consolidated
# dashboard. It is never consulted for an access-control decision by
# itself - every read still goes through the exact same
# resolve_workspace() membership check every other route uses, per
# client workspace. An agency employee with a link-visible client but no
# personal Membership row in that client's workspace sees nothing for it.
class AgencyClientLink(Base, TimestampMixin):
    __tablename__ = "agency_client_links"
    __table_args__ = (
        UniqueConstraint("agency_workspace_id", "client_workspace_id", name="uq_agency_client_links_agency_client"),
    )

    id: Mapped[str] = pk_column()
    agency_workspace_id: Mapped[str] = mapped_column(String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    client_workspace_id: Mapped[str] = mapped_column(String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)
    added_by_id: Mapped[str | None] = mapped_column(String(32))


class ClientReportConfig(Base, TimestampMixin):
    """Per-client report branding/schedule, owned by the agency workspace
    managing that client - not the client workspace itself (a client
    does not configure how their own agency brands a report to them)."""

    __tablename__ = "client_report_configs"
    __table_args__ = (
        UniqueConstraint("agency_workspace_id", "client_workspace_id", name="uq_client_report_configs_agency_client"),
    )

    id: Mapped[str] = pk_column()
    agency_workspace_id: Mapped[str] = mapped_column(String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    client_workspace_id: Mapped[str] = mapped_column(String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    brand_name: Mapped[str | None] = mapped_column(String(200))
    brand_logo_url: Mapped[str | None] = mapped_column(String(2048))
    sections: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    schedule_frequency: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    last_generated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


# ------------------------------------------------------- Phase 11.5: Shopify
SHOPIFY_RESOURCE_TYPES = ("product", "page", "collection")


class ShopifyResourceVersion(Base):
    """Shopify has no built-in version history for these fields, so
    RankSEO keeps its own before/after record per change - the mechanism
    'rollback' actually means here: write the stored previous value back
    through the same update_* call that applied the change."""

    __tablename__ = "shopify_resource_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "workspace_id"], ["sites.id", "sites.workspace_id"], ondelete="CASCADE",
            name="fk_shopify_resource_versions_site_id_workspace_id",
        ),
        Index("ix_shopify_resource_versions_site_id_resource", "site_id", "resource_type", "resource_id"),
        CheckConstraint(f"resource_type in {SHOPIFY_RESOURCE_TYPES!r}", name="shopify_resource_type_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(20), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(60), nullable=False)
    previous_title_tag: Mapped[str | None] = mapped_column(String(300))
    previous_description_tag: Mapped[str | None] = mapped_column(Text)
    new_title_tag: Mapped[str | None] = mapped_column(String(300))
    new_description_tag: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="applied", nullable=False)
    applied_by_id: Mapped[str | None] = mapped_column(String(32))
    applied_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    rolled_back_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


# ============================================================ Phase 12: billing
# Plans are DATA, not hardcoded Python constants - CLAUDE.md: "do not
# hardcode unvalidated commercial assumptions into the core
# architecture." limits is a JSON dict (e.g. {"max_sites": 1,
# "max_pages_per_crawl": 1000, "max_team_members": 3}); the enforcement
# code (usage.py) reads these dynamically, so a plan's limits can change
# without a migration or a deploy.
class Plan(Base, TimestampMixin):
    __tablename__ = "plans"
    __table_args__ = (UniqueConstraint("code", name="uq_plans_code"),)

    id: Mapped[str] = pk_column()
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    monthly_price_cents: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    limits: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    features: Mapped[list[str]] = mapped_column(default=list, nullable=False)
    stripe_price_id: Mapped[str | None] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


SUBSCRIPTION_STATES = ("trialing", "active", "past_due", "canceled", "incomplete")


class Subscription(Base, TimestampMixin):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("workspace_id", name="uq_subscriptions_workspace_id"),
        CheckConstraint(f"status in {SUBSCRIPTION_STATES!r}", name="subscription_status_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_id: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="trialing", nullable=False)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(120))
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(120))
    current_period_start: Mapped[datetime | None] = mapped_column(UTCDateTime)
    current_period_end: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    canceled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class BillingWebhookEvent(Base):
    """Every processed Stripe event, keyed by Stripe's own event id -
    idempotent processing: a redelivered webhook (Stripe retries on any
    non-2xx) is a safe no-op, never double-applied."""

    __tablename__ = "billing_webhook_events"
    __table_args__ = (UniqueConstraint("stripe_event_id", name="uq_billing_webhook_events_stripe_event_id"),)

    id: Mapped[str] = pk_column()
    stripe_event_id: Mapped[str] = mapped_column(String(120), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(String(32))
    processed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)


# ------------------------------------------------------- Phase 12.3: usage metering
USAGE_METRICS = (
    "sites", "pages_crawled", "crawl_jobs", "metadata_candidates", "publishing_operations",
    "experiments", "competitor_monitors", "team_members", "api_requests",
)


class UsageCounter(Base):
    """One row per (workspace, metric, period). Incremented with a
    single atomic UPDATE (see usage.py::increment) - safe under
    concurrent writers without an explicit row lock, because a single
    UPDATE ... SET count = count + 1 is already atomic at the database
    engine level on both SQLite and PostgreSQL."""

    __tablename__ = "usage_counters"
    __table_args__ = (
        UniqueConstraint("workspace_id", "metric", "period", name="uq_usage_counters_workspace_metric_period"),
        CheckConstraint(f"metric in {USAGE_METRICS!r}", name="usage_metric_valid"),
    )

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str] = mapped_column(String(32), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    metric: Mapped[str] = mapped_column(String(40), nullable=False)
    period: Mapped[str] = mapped_column(String(10), nullable=False)  # "YYYY-MM", operational quota window - distinct from the commercial subscription period
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)


# --------------------------------------------------------- Phase 12.5/12.6: admin/privacy
class AccountDeletionRequest(Base, TimestampMixin):
    __tablename__ = "account_deletion_requests"

    id: Mapped[str] = pk_column()
    workspace_id: Mapped[str | None] = mapped_column(String(32), index=True)
    user_id: Mapped[str | None] = mapped_column(String(32), index=True)
    requested_by_id: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    scheduled_for: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class PlatformAlert(Base):
    """An operational alert a platform admin should see - job failure
    spikes, a connection in persistent error state, etc. Not a customer-
    facing notification."""

    __tablename__ = "platform_alerts"
    __table_args__ = (Index("ix_platform_alerts_created_at_resolved", "created_at", "resolved_at"),)

    id: Mapped[str] = pk_column()
    severity: Mapped[str] = mapped_column(String(20), default="warning", nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    summary: Mapped[str] = mapped_column(String(300), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
