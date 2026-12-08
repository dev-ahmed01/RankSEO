"""Request and response schemas, with one consistent error and page envelope."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")


# ------------------------------------------------------------------ envelopes
class ErrorDetail(BaseModel):
    code: str
    message: str
    field: str | None = None
    hint: str | None = None


class ErrorResponse(BaseModel):
    """Every non-2xx response from /api/v1 uses this shape."""

    error: ErrorDetail
    request_id: str | None = None


class PageMeta(BaseModel):
    total: int
    limit: int
    offset: int
    has_more: bool
    sort: str | None = None
    order: Literal["asc", "desc"] | None = None


class Paginated(BaseModel, Generic[T]):
    items: list[T]
    meta: PageMeta


class DataProvenance(BaseModel):
    """Attached to every analytics payload so the UI can label its source."""

    source: str
    is_demo_data: bool
    grain: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    final_through: date | None = None
    rows: int | None = None
    caveats: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------- auth
class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class RegisterOwnerRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=256)
    full_name: str | None = Field(default=None, max_length=200)
    workspace_name: str = Field(min_length=2, max_length=200)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class UserOut(ApiModel):
    id: str
    email: str
    full_name: str | None
    is_platform_admin: bool
    last_login_at: datetime | None


class MembershipOut(ApiModel):
    id: str
    workspace_id: str
    user_id: str
    role: str
    created_at: datetime
    user_email: str | None = None
    user_name: str | None = None
    # Returned exactly once, when an owner adds a member and lets RankSEO
    # generate the first password. Never stored in plaintext, never logged.
    initial_password: str | None = None


class WorkspaceOut(ApiModel):
    id: str
    name: str
    slug: str
    kind: str
    created_at: datetime
    role: str | None = None
    site_count: int | None = None


class SessionOut(BaseModel):
    user: UserOut
    workspaces: list[WorkspaceOut]
    csrf_token: str
    expires_at: datetime


class InviteMemberRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["owner", "editor", "viewer"]
    full_name: str | None = Field(default=None, max_length=200)
    initial_password: str | None = Field(default=None, min_length=12, max_length=256)


class UpdateMemberRequest(BaseModel):
    role: Literal["owner", "editor", "viewer"]


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    kind: Literal["live", "demo"] = "live"


# --------------------------------------------------------------------- sites
class CreateSiteRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    url_prefix: str = Field(min_length=8, max_length=500)
    property_kind: Literal["url_prefix", "domain"] = "url_prefix"
    authorisation_confirmed: bool = False
    gsc_property_id: str | None = Field(default=None, max_length=300)

    @field_validator("url_prefix")
    @classmethod
    def _must_be_https(cls, value: str) -> str:
        lowered = value.strip().lower()
        if not lowered.startswith(("https://", "http://")):
            raise ValueError("Enter a full URL starting with https://")
        return value.strip()


class UpdateSiteRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    authorisation_confirmed: bool | None = None
    gsc_property_id: str | None = Field(default=None, max_length=300)
    crawl_max_pages: int | None = Field(default=None, ge=1, le=20000)
    crawl_requests_per_second: float | None = Field(default=None, ge=0.1, le=10.0)


class SiteOut(ApiModel):
    id: str
    workspace_id: str
    name: str
    origin: str
    url_prefix: str
    property_kind: str
    is_verified: bool
    verified_at: datetime | None
    verification_method: str | None
    authorisation_confirmed: bool
    is_fixture_origin: bool
    gsc_property_id: str | None
    crawl_max_pages: int | None
    crawl_requests_per_second: float | None
    created_at: datetime
    page_count: int | None = None
    last_crawl_at: datetime | None = None
    has_search_data: bool | None = None


class BusinessProfileIn(BaseModel):
    business_name: str = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=120)
    locale: str = Field(default="en-GB", max_length=20)
    brand_terms: list[str] = Field(default_factory=list, max_length=50)
    served_countries: list[str] = Field(default_factory=list, max_length=100)
    served_cities: list[str] = Field(default_factory=list, max_length=300)
    served_services: list[str] = Field(default_factory=list, max_length=300)
    excluded_locations: list[str] = Field(default_factory=list, max_length=300)
    excluded_services: list[str] = Field(default_factory=list, max_length=300)
    synonyms: dict[str, list[str]] = Field(default_factory=dict)
    brand_constraints: str | None = Field(default=None, max_length=4000)
    conversion_goals: list[str] = Field(default_factory=list, max_length=50)
    scoring_settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator(
        "brand_terms", "served_countries", "served_cities", "served_services",
        "excluded_locations", "excluded_services", "conversion_goals",
        mode="before",
    )
    @classmethod
    def _clean_list(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = [part for part in value.split(",")]
        if isinstance(value, list):
            return [str(item).strip()[:120] for item in value if str(item).strip()]
        return value


class BusinessProfileOut(ApiModel):
    id: str
    site_id: str
    business_name: str
    category: str | None
    locale: str
    brand_terms: list[str]
    served_countries: list[str]
    served_cities: list[str]
    served_services: list[str]
    excluded_locations: list[str]
    excluded_services: list[str]
    synonyms: dict[str, Any]
    brand_constraints: str | None
    conversion_goals: list[str]
    scoring_settings: dict[str, Any]
    updated_at: datetime


class VerificationStartRequest(BaseModel):
    method: Literal["well_known", "dns_txt", "google_property"]
    authorisation_confirmed: bool = False


class VerificationInstructionsOut(BaseModel):
    method: str
    token: str
    expected_value: str
    location: str
    instructions: str
    expires_at: str
    status: str
    last_error: str | None = None


class VerificationCheckOut(BaseModel):
    verified: bool
    method: str
    detail: str
    job_id: str | None = None


# -------------------------------------------------------------------- crawls
class StartCrawlRequest(BaseModel):
    max_pages: int | None = Field(default=None, ge=1, le=20000)
    max_depth: int | None = Field(default=None, ge=1, le=20)
    requests_per_second: float | None = Field(default=None, ge=0.1, le=10.0)


class CrawlRunOut(ApiModel):
    id: str
    site_id: str
    status: str
    trigger: str
    max_pages: int
    max_depth: int
    requests_per_second: float
    pages_discovered: int
    pages_fetched: int
    pages_failed: int
    pages_blocked: int
    issues_summary: dict[str, Any]
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    data_source: str
    job_run_id: str | None
    job_progress: float | None = None
    job_message: str | None = None


# --------------------------------------------------------------------- pages
class PageOut(ApiModel):
    id: str
    site_id: str
    url: str
    url_path: str
    final_url: str | None
    status_code: int | None
    response_time_ms: int | None
    title: str | None
    meta_description: str | None
    h1: str | None
    canonical_url: str | None
    robots_meta: str | None
    x_robots_tag: str | None
    word_count: int | None
    internal_link_count: int
    inbound_internal_links: int
    has_json_ld: bool
    json_ld_valid: bool | None
    json_ld_types: list[str]
    crawl_eligible: bool
    crawl_block_reason: str | None
    inferred_indexable: bool | None
    indexability_reasons: list[str]
    google_index_status: str
    is_canonical_self: bool | None
    issues: list[str]
    depth: int
    discovered_via: str | None
    first_seen_at: datetime
    last_crawled_at: datetime | None
    is_active: bool
    data_source: str
    clicks_28d: int | None = None
    impressions_28d: int | None = None
    ctr_28d: float | None = None
    avg_position_28d: float | None = None


class PageSnapshotOut(ApiModel):
    id: str
    page_id: str
    crawl_run_id: str
    captured_at: datetime
    status_code: int | None
    response_time_ms: int | None
    title: str | None
    meta_description: str | None
    h1: str | None
    canonical_url: str | None
    robots_meta: str | None
    word_count: int | None
    content_fingerprint: str | None
    issues: list[str]
    inferred_indexable: bool | None
    indexability_reasons: list[str]
    data_source: str


class PageDetailOut(BaseModel):
    page: PageOut
    snapshots: list[PageSnapshotOut]
    headings: dict[str, Any]
    visible_text_excerpt: str | None
    redirect_chain: list[str]
    top_queries: list[dict[str, Any]]
    provenance: DataProvenance


# -------------------------------------------------------------------- search
class SearchAnalyticsQuery(BaseModel):
    start_date: date | None = None
    end_date: date | None = None
    compare: bool = True
    window_days: int = Field(default=28, ge=1, le=180)
    dimension: Literal["date", "page", "query", "device", "country"] = "date"
    source: str | None = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)
    search: str | None = Field(default=None, max_length=200)


class MetricBlock(BaseModel):
    clicks: int
    impressions: int
    ctr: float | None
    avg_position: float | None
    days_covered: int | None = None


class MetricComparison(BaseModel):
    current: MetricBlock
    prior: MetricBlock | None = None
    clicks_change: float | None = None
    impressions_change: float | None = None
    ctr_change_pp: float | None = None
    position_change: float | None = None


class TimeseriesPoint(BaseModel):
    date: date
    clicks: int
    impressions: int
    ctr: float | None
    avg_position: float | None
    is_final: bool


class SearchAnalyticsOut(BaseModel):
    totals: MetricComparison
    timeseries: list[TimeseriesPoint]
    rows: list[dict[str, Any]]
    meta: PageMeta
    provenance: DataProvenance
    windows: dict[str, Any]


class ImportPreviewOut(BaseModel):
    shape: str
    grain: str
    dimensions: list[str]
    rows_received: int
    rows_accepted: int
    rows_rejected: int
    rejections: dict[str, int]
    rejection_samples: list[dict[str, Any]]
    preview: list[dict[str, Any]]
    detected_columns: dict[str, str]
    period_start: date | None
    period_end: date | None
    notes: list[str]
    staging_token: str | None = None


class SearchImportOut(ApiModel):
    id: str
    site_id: str
    source: str
    grain: str
    status: str
    filename: str | None
    property_id: str | None
    period_start: date | None
    period_end: date | None
    rows_received: int
    rows_accepted: int
    rows_rejected: int
    rows_duplicate: int
    is_aggregate_period: bool
    coverage_notes: str | None
    rejection_report: dict[str, Any]
    created_at: datetime
    finished_at: datetime | None


# -------------------------------------------------------------- integrations
class IntegrationStatusOut(BaseModel):
    provider: str
    configured: bool
    status: str
    external_account: str | None
    scopes: list[str]
    available_properties: list[str]
    connected_at: datetime | None
    last_sync_at: datetime | None
    last_error: str | None
    coverage: list[dict[str, Any]] = Field(default_factory=list)
    setup_hint: str | None = None


class GoogleAuthorizeOut(BaseModel):
    authorize_url: str


class SelectPropertyRequest(BaseModel):
    site_id: str
    property_id: str = Field(min_length=1, max_length=300)


class SyncRequest(BaseModel):
    backfill_days: int | None = Field(default=None, ge=1, le=490)
    start_date: date | None = None


# ------------------------------------------------------------- intelligence
class ClusterOut(ApiModel):
    id: str
    site_id: str
    cluster_key: str
    label: str
    intent: str
    intent_confidence: float
    is_branded: bool | None
    head_terms: list[str]
    geo_terms: list[str]
    service_terms: list[str]
    query_count: int
    clicks: int
    impressions: int
    ctr: float | None
    avg_position: float | None
    is_excluded: bool
    exclusion_reasons: list[str]
    window_start: date | None
    window_end: date | None
    rule_version: str
    data_source: str


class ClusterMemberOut(ApiModel):
    id: str
    query: str
    query_normalised: str
    similarity: float
    clicks: int
    impressions: int
    assignment: str


class ClusterDetailOut(BaseModel):
    cluster: ClusterOut
    members: list[ClusterMemberOut]
    pages: list[dict[str, Any]]
    provenance: DataProvenance


class OpportunityOut(ApiModel):
    id: str
    site_id: str
    type: str
    kind: str
    status: str
    title: str
    page_id: str | None
    page_url: str | None
    cluster_id: str | None
    cluster_label: str | None
    recommended_action: str
    recommendation_detail: str | None
    reason_codes: list[str]
    explanation: str
    score: float | None
    score_display: int | None
    is_provisional: bool
    confidence: str
    clicks: int
    impressions: int
    ctr: float | None
    avg_position: float | None
    baseline_ctr: float | None
    baseline_sample: int | None
    incremental_clicks_estimate: float | None
    trend_change_pct: float | None
    requires_review: bool
    is_excluded: bool
    exclusion_reasons: list[str]
    status_note: str | None
    status_changed_at: datetime | None
    owner_user_id: str | None
    reopen_count: int
    rule_version: str
    window_start: date | None
    window_end: date | None
    data_source: str
    created_at: datetime
    updated_at: datetime


class OpportunityEvidenceOut(ApiModel):
    id: str
    kind: str
    label: str
    value: dict[str, Any]
    source: str
    observed_from: date | None
    observed_to: date | None
    created_at: datetime


class OpportunityDetailOut(BaseModel):
    opportunity: OpportunityOut
    evidence: list[OpportunityEvidenceOut]
    score_components: dict[str, Any]
    coverage: dict[str, Any]
    page: PageOut | None
    cluster: ClusterOut | None
    provenance: DataProvenance


class UpdateOpportunityRequest(BaseModel):
    status: Literal["new", "reviewing", "accepted", "dismissed", "deferred"]
    note: str | None = Field(default=None, max_length=2000)
    owner_user_id: str | None = None


class BulkUpdateOpportunityRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    status: Literal["new", "reviewing", "accepted", "dismissed", "deferred"]
    note: str | None = Field(default=None, max_length=2000)


class OpportunityRunOut(ApiModel):
    id: str
    site_id: str
    status: str
    trigger: str
    rule_version: str
    weights: dict[str, Any]
    window_days: int
    current_window_start: date | None
    current_window_end: date | None
    prior_window_start: date | None
    prior_window_end: date | None
    clusters_built: int
    opportunities_created: int
    opportunities_updated: int
    opportunities_closed: int
    excluded_count: int
    coverage: dict[str, Any]
    data_source: str
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class ExcludedQueryOut(ApiModel):
    id: str
    query: str
    cluster_label: str | None
    impressions: int
    clicks: int
    reasons: list[str]
    matched_terms: list[str]
    created_at: datetime


# ---------------------------------------------------------------- jobs/audit
class JobOut(ApiModel):
    id: str
    workspace_id: str
    site_id: str | None
    kind: str
    status: str
    progress: float
    progress_message: str | None
    attempts: int
    max_attempts: int
    error: str | None
    result: dict[str, Any]
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested_at: datetime | None


class AuditEventOut(ApiModel):
    id: str
    workspace_id: str | None
    actor_user_id: str | None
    actor_email: str | None
    action: str
    target_type: str | None
    target_id: str | None
    summary: str | None
    metadata_json: dict[str, Any] = Field(alias="metadata_json")
    created_at: datetime


# ------------------------------------------------------------------ overview
class OverviewCard(BaseModel):
    key: str
    label: str
    value: float | int | None
    unit: str | None = None
    change: float | None = None
    change_unit: str | None = None
    note: str | None = None


class OverviewOut(BaseModel):
    site: SiteOut
    cards: list[OverviewCard]
    timeseries: list[TimeseriesPoint]
    top_pages: list[dict[str, Any]]
    top_queries: list[dict[str, Any]]
    opportunity_summary: dict[str, Any]
    crawl_summary: dict[str, Any]
    provenance: DataProvenance
    windows: dict[str, Any]


class HealthOut(BaseModel):
    status: str
    version: str
    environment: str
    database: str
    migrations_applied: bool | None = None
    worker_queue: dict[str, int] | None = None
    checks: dict[str, Any] = Field(default_factory=dict)


# ============================================================================
# Batch 2 — Phase 4: adaptive SEO metadata engine
# ============================================================================
class PageProfileOut(ApiModel):
    # Was a plain BaseModel - model_validate(orm_object) always raised
    # (Pydantic v2 requires from_attributes=True to read attributes off
    # a non-dict/non-model instance). Confirmed by actually calling
    # GET /sites/{id}/optimisation/recommendations/{id} for the first
    # time - no existing test calls this specific route, so this had
    # never been exercised.
    page_id: str
    site_id: str
    canonical_url: str | None
    page_category: str
    primary_intent: str | None
    primary_intent_confidence: float | None
    secondary_intents: list[str]
    cluster_ids: list[str]
    cluster_labels: list[str]
    clicks_28d: int
    impressions_28d: int
    ctr_28d: float | None
    avg_position_28d: float | None
    business_relevance: float | None
    business_name: str | None
    business_category: str | None
    served_locations: list[str]
    excluded_locations: list[str]
    served_services: list[str]
    excluded_services: list[str]
    brand_terms: list[str]
    brand_constraints: str | None
    verified_facts: dict[str, Any]
    optimisation_status: str
    previous_metadata_version_count: int
    previous_outcomes: list[str]
    is_eligible: bool
    ineligibility_reasons: list[str]
    evidence_through: datetime | None
    evidence_sources: list[str]
    computed_at: datetime


class MetadataCandidateValidationOut(ApiModel):
    id: str
    rule_code: str
    severity: str
    passed: bool
    message: str


class MetadataCandidateOut(ApiModel):
    id: str
    page_id: str
    opportunity_id: str | None
    cluster_id: str | None
    strategy: str
    title: str
    description: str
    rationale: str
    score: float | None
    score_display: int | None
    score_components: dict[str, Any]
    confidence: str
    hard_failures: list[str]
    warnings: list[str]
    status: str
    rule_version: str
    title_pixel_width_estimate: int | None
    description_pixel_width_estimate: int | None
    validations: list[MetadataCandidateValidationOut] = Field(default_factory=list)


class OptimisationApprovalOut(ApiModel):
    id: str
    actor_user_id: str | None
    action: str
    previous_status: str
    new_status: str
    note: str | None
    created_at: datetime


class OptimisationRecommendationOut(ApiModel):
    id: str
    site_id: str
    page_id: str
    opportunity_id: str | None
    cluster_id: str | None
    selected_candidate_id: str | None
    alternative_candidate_ids: list[str]
    existing_title: str | None
    existing_description: str | None
    reason: str
    business_relevance: float | None
    expected_opportunity: dict[str, Any]
    supporting_data: dict[str, Any]
    quality_score: float | None
    risk_assessment: dict[str, Any]
    recommended_duration_days: int
    status: str
    status_note: str | None
    status_changed_at: datetime | None
    revalidated_at: datetime | None
    revalidation_passed: bool | None
    deployment_version_id: str | None
    experiment_id: str | None
    rule_version: str
    scheduled_for: datetime | None
    created_at: datetime
    updated_at: datetime
    page_url: str | None = None
    page_path: str | None = None


class OptimisationRecommendationDetailOut(BaseModel):
    recommendation: OptimisationRecommendationOut
    selected_candidate: MetadataCandidateOut | None
    alternative_candidates: list[MetadataCandidateOut]
    approvals: list[OptimisationApprovalOut]
    profile: PageProfileOut | None


class GenerateRequest(BaseModel):
    page_id: str | None = None
    opportunity_id: str | None = None
    force_new: bool = False


class BulkGenerateRequest(BaseModel):
    page_ids: list[str] | None = None
    page_category: str | None = None
    geo: str | None = None
    cluster_id: str | None = None
    missing_metadata: bool = False
    duplicate_metadata: bool = False
    high_priority: bool = False
    min_score: float | None = None
    declining_performance: bool = False
    limit: int = Field(default=200, ge=1, le=5000)


class UpdateRecommendationRequest(BaseModel):
    status: Literal[
        "under_review", "approved", "scheduled", "rejected", "cancelled", "measuring",
        "retained", "rollback", "superseded",
    ]
    note: str | None = Field(default=None, max_length=2000)
    scheduled_for: datetime | None = None
    selected_candidate_id: str | None = None


class BulkUpdateRecommendationRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    status: Literal["approved", "rejected", "cancelled"]
    note: str | None = Field(default=None, max_length=2000)


class OptimisationSummaryOut(BaseModel):
    by_status: dict[str, int]
    needs_review: int
    average_quality_score: float | None
    recent_generation_jobs: list[dict[str, Any]] = Field(default_factory=list)


class MetadataScoringSettingsOut(BaseModel):
    rule_version: str
    weights: dict[str, float]
    documentation: str
    notes: list[str]


class UpdateMetadataScoringSettingsRequest(BaseModel):
    weights: dict[str, float] | None = None


# ===========================================================================
# Batch 2 — Phase 5: embedded website optimisation connector
# ===========================================================================
class ConnectorInstallationOut(ApiModel):
    id: str
    site_id: str
    framework: str
    status: str
    publishing_enabled: bool
    signing_public_key: str
    current_manifest_version: int
    last_heartbeat_at: datetime | None
    last_sync_at: datetime | None
    emergency_freeze: bool
    created_at: datetime


class ConnectorInstallRequest(BaseModel):
    framework: Literal["nextjs", "node_ssr", "custom_cms"] = "nextjs"


class ConnectorCredentialOut(ApiModel):
    id: str
    label: str
    scopes: list[str]
    token_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    expires_at: datetime | None


class ConnectorCredentialCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    scopes: list[Literal["manifest_read", "heartbeat_write", "ack_write"]] = Field(min_length=1, max_length=3)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ConnectorCredentialCreatedOut(BaseModel):
    credential: ConnectorCredentialOut
    token: str  # shown exactly once; never retrievable again


class PublishingPolicyOut(ApiModel):
    mode: str
    min_quality_score: float
    min_evidence_confidence: str
    approved_url_patterns: list[str]
    excluded_url_patterns: list[str]
    protected_path_patterns: list[str]
    max_changes_per_period: int
    period_days: int
    min_interval_days_between_changes: int
    experiment_eligible_only: bool
    emergency_freeze: bool


class UpdatePublishingPolicyRequest(BaseModel):
    mode: Literal["monitor_only", "approval_required", "policy_based_automation"] | None = None
    min_quality_score: float | None = Field(default=None, ge=0, le=100)
    min_evidence_confidence: Literal["low", "medium", "high"] | None = None
    approved_url_patterns: list[str] | None = None
    excluded_url_patterns: list[str] | None = None
    protected_path_patterns: list[str] | None = None
    max_changes_per_period: int | None = Field(default=None, ge=1, le=10_000)
    period_days: int | None = Field(default=None, ge=1, le=365)
    min_interval_days_between_changes: int | None = Field(default=None, ge=0, le=365)
    experiment_eligible_only: bool | None = None


class MetadataVersionOut(ApiModel):
    id: str
    page_id: str
    page_url: str
    recommendation_id: str | None
    version_number: int
    previous_title: str | None
    previous_description: str | None
    published_title: str
    published_description: str
    approved_at: datetime | None
    deployed_at: datetime | None
    acknowledged_at: datetime | None
    verified_at: datetime | None
    state: str
    is_rollback: bool
    google_index_status: str
    verification_result: dict[str, Any]


class DeploymentEventOut(ApiModel):
    id: str
    event_type: str
    version_number: int | None
    detail: dict[str, Any]
    created_at: datetime


class DeploymentVerificationResultOut(ApiModel):
    id: str
    checked_at: datetime
    http_status: int | None
    observed_title: str | None
    observed_description: str | None
    title_matches: bool | None
    description_matches: bool | None
    canonical_unchanged: bool | None
    robots_unchanged: bool | None
    duplicate_or_conflicting: bool
    passed: bool
    issues: list[str]
    error: str | None


class PublishRequest(BaseModel):
    recommendation_id: str


class PublishResultOut(BaseModel):
    metadata_version: MetadataVersionOut
    manifest_version: int
    policy_allowed: bool
    policy_reasons: list[str]


class RollbackRequest(BaseModel):
    page_id: str
    reason: str | None = Field(default=None, max_length=1000)


class BulkRollbackRequest(BaseModel):
    page_ids: list[str] = Field(min_length=1, max_length=500)
    reason: str | None = Field(default=None, max_length=1000)


class EmergencyFreezeRequest(BaseModel):
    enabled: bool


class ConnectorManifestOut(BaseModel):
    """The exact, minimal contract served to the connector — never the usual
    envelope, since the SDK verifies this payload byte-for-byte against the
    signature and must not have to guess which wrapper fields are real."""

    payload: dict[str, Any]
    signature: str


class ConnectorHeartbeatRequest(BaseModel):
    applied_manifest_version: int | None = None
    sdk_version: str | None = Field(default=None, max_length=40)


class ConnectorAckRequest(BaseModel):
    version_number: int
    applied: bool
    detail: dict[str, Any] | None = None


# ===========================================================================
# Batch 2 — Phase 6: experimentation and continuous learning
# ===========================================================================
class ExperimentGroupMemberOut(ApiModel):
    page_id: str
    role: str


class ExperimentEvaluationOut(ApiModel):
    id: str
    decision: str
    effect_size: float | None
    z_score: float | None
    confidence: str
    contamination_flags: list[str]
    evidence: dict[str, Any]
    rule_version: str
    proposed_action: str | None
    action_status: str
    action_note: str | None
    action_applied_at: datetime | None
    created_at: datetime


class ExperimentOut(ApiModel):
    id: str
    site_id: str
    page_id: str
    page_url: str | None = None
    recommendation_id: str | None
    metadata_version_id: str | None
    experiment_type: str
    mode: str
    status: str
    baseline_start: date
    baseline_end: date
    observation_start: date
    observation_end: date
    observation_days: int
    consecutive_non_improved_count: int
    concluded_at: datetime | None
    created_at: datetime
    updated_at: datetime
    latest_evaluation: ExperimentEvaluationOut | None = None


class CreateExperimentRequest(BaseModel):
    page_id: str
    metadata_version_id: str
    experiment_type: Literal["title", "description", "combined", "keyword", "geo", "commercial_intent", "benefit_led"]
    mode: Literal["controlled_group", "single_page_observational"] = "single_page_observational"
    control_page_ids: list[str] = Field(default_factory=list, max_length=50)
    observation_days: int = Field(default=28, ge=7, le=180)


class EvaluateExperimentRequest(BaseModel):
    auto_apply: bool | None = None


class LearningRecordOut(ApiModel):
    id: str
    site_id: str
    dimension_type: str
    dimension_key: str
    improved_count: int
    declined_count: int
    no_effect_count: int
    compromised_count: int
    preference_score: float
    confidence: str
    updated_at: datetime


# ------------------------------------------------------ Phase 7: technical SEO
class TechnicalIssueOut(ApiModel):
    id: str
    site_id: str
    rule_id: str
    rule_version: str
    category: str
    severity: str
    confidence: str
    title: str
    page_id: str | None
    page_url: str | None
    affected_page_ids: list[str]
    affected_page_count: int
    evidence: dict[str, Any]
    remediation: str
    automation_eligible: bool
    requires_verification: bool
    status: str
    status_note: str | None
    assigned_user_id: str | None
    first_detected_at: datetime
    last_detected_at: datetime
    resolved_at: datetime | None
    reopen_count: int
    created_at: datetime
    updated_at: datetime


class TechnicalIssueDetailOut(BaseModel):
    issue: TechnicalIssueOut
    page: PageOut | None
    provenance: DataProvenance


class UpdateTechnicalIssueRequest(BaseModel):
    status: Literal[
        "detected", "reviewed", "fix_proposed", "approved", "applied", "verified",
        "resolved", "false_positive", "accepted_risk", "deferred", "failed_remediation",
    ]
    note: str | None = Field(default=None, max_length=2000)
    assigned_user_id: str | None = None


class BulkUpdateTechnicalIssueRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    status: Literal[
        "detected", "reviewed", "fix_proposed", "approved", "applied", "verified",
        "resolved", "false_positive", "accepted_risk", "deferred", "failed_remediation",
    ]
    note: str | None = Field(default=None, max_length=2000)


class TechnicalAuditRunOut(ApiModel):
    id: str
    site_id: str
    status: str
    trigger: str
    rule_version: str
    pages_evaluated: int
    issues_detected: int
    issues_new: int
    issues_reopened: int
    issues_auto_resolved: int
    coverage: dict[str, Any]
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class TechnicalHealthCategoryOut(BaseModel):
    score: float
    deduction: float
    open_issue_count: int
    weight: float


class TechnicalHealthOut(BaseModel):
    overall_score: float | None
    categories: dict[str, TechnicalHealthCategoryOut]
    coverage: dict[str, Any]
    is_provisional: bool
    rule_version: str
    history: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------- Phase 8: content intelligence
class ContentGapBriefOut(ApiModel):
    id: str
    site_id: str
    page_id: str
    page_url: str
    cluster_id: str
    cluster_label: str
    intent: str
    title: str
    existing_coverage_summary: str
    coverage_score: float
    missing_terms: list[str]
    missing_questions: list[str]
    suggested_headings: list[str]
    relevant_business_facts: list[str]
    suggested_internal_link_page_ids: list[str]
    priority: float
    confidence: str
    evidence: dict[str, Any]
    status: str
    status_note: str | None
    rule_version: str
    created_at: datetime
    updated_at: datetime


class UpdateContentGapBriefRequest(BaseModel):
    status: Literal["new", "reviewing", "drafted", "dismissed"]
    note: str | None = Field(default=None, max_length=2000)


class InternalLinkRecommendationOut(ApiModel):
    id: str
    site_id: str
    source_page_id: str
    source_page_url: str
    destination_page_id: str
    destination_page_url: str
    suggested_anchor_text: str
    reason: str
    topic_similarity: float
    business_relevance: float
    estimated_benefit: float
    confidence: str
    existing_link_status: str
    status: str
    status_note: str | None
    rule_version: str
    created_at: datetime
    updated_at: datetime


class UpdateLinkRecommendationRequest(BaseModel):
    status: Literal["new", "reviewing", "accepted", "dismissed"]
    note: str | None = Field(default=None, max_length=2000)


class LinkGraphStatsOut(BaseModel):
    page_count: int
    orphan_candidates: int
    avg_inbound_links: float
    max_depth: int


# --------------------------------------------------------- Phase 9: competitors
class CompetitorDomainOut(ApiModel):
    id: str
    site_id: str
    name: str
    domain: str
    geographic_markets: list[str]
    business_category: str | None
    relevant_services: list[str]
    monitoring_scope: list[str]
    notes: str | None
    monitoring_frequency: str
    is_active: bool
    last_monitored_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CreateCompetitorDomainRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    domain: str = Field(min_length=3, max_length=300)
    geographic_markets: list[str] = Field(default_factory=list, max_length=20)
    business_category: str | None = Field(default=None, max_length=120)
    relevant_services: list[str] = Field(default_factory=list, max_length=30)
    monitoring_scope: list[str] = Field(default_factory=list, max_length=20)
    notes: str | None = Field(default=None, max_length=2000)
    monitoring_frequency: Literal["manual", "daily", "weekly"] = "manual"


class UpdateCompetitorDomainRequest(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    geographic_markets: list[str] | None = Field(default=None, max_length=20)
    business_category: str | None = Field(default=None, max_length=120)
    relevant_services: list[str] | None = Field(default=None, max_length=30)
    monitoring_scope: list[str] | None = Field(default=None, max_length=20)
    notes: str | None = Field(default=None, max_length=2000)
    monitoring_frequency: Literal["manual", "daily", "weekly"] | None = None
    is_active: bool | None = None


class CompetitorPageSnapshotOut(ApiModel):
    id: str
    competitor_id: str
    url: str
    fetched_at: datetime
    status_code: int | None
    title: str | None
    meta_description: str | None
    word_count: int | None
    changed_from_previous: bool
    error: str | None


# ---------------------------------------------------------- Phase 9: geographic
class BusinessLocationOut(ApiModel):
    id: str
    site_id: str
    name: str
    address_line1: str | None
    address_line2: str | None
    city: str
    region: str | None
    country: str
    postal_code: str | None
    phone: str | None
    is_physical: bool
    verified: bool
    location_page_id: str | None
    created_at: datetime
    updated_at: datetime


class CreateBusinessLocationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    address_line1: str | None = Field(default=None, max_length=300)
    address_line2: str | None = Field(default=None, max_length=300)
    city: str = Field(min_length=1, max_length=120)
    region: str | None = Field(default=None, max_length=120)
    country: str = Field(min_length=1, max_length=120)
    postal_code: str | None = Field(default=None, max_length=40)
    phone: str | None = Field(default=None, max_length=60)
    is_physical: bool = True
    verified: bool = False
    location_page_id: str | None = None


class GeographicEntityOut(ApiModel):
    id: str
    site_id: str
    name: str
    is_served: bool
    is_excluded: bool
    observed_impressions: int
    observed_clicks: int
    has_location_page: bool
    matched_page_id: str | None
    last_evaluated_at: datetime


class LocalSeoAssessmentOut(ApiModel):
    id: str
    site_id: str
    overall_score: float | None
    name_consistency_score: float | None
    address_consistency_score: float | None
    contact_consistency_score: float | None
    completeness_score: float | None
    issues: list[str]
    evidence: dict[str, Any]
    rule_version: str
    created_at: datetime


# ------------------------------------------------------ Phase 9: AI search / GEO-AEO
class GeoAeoReadinessOut(ApiModel):
    id: str
    site_id: str
    overall_score: float | None
    component_scores: dict[str, Any]
    coverage: dict[str, Any]
    is_provisional: bool
    rule_version: str
    created_at: datetime


class AiVisibilityObservationOut(ApiModel):
    id: str
    site_id: str
    source_platform: str
    query: str
    observed_date: date
    geographic_context: str | None
    language: str | None
    was_mentioned: bool
    was_cited: bool
    cited_url: str | None
    evidence: str | None
    limitations: str | None
    created_at: datetime


class CreateAiVisibilityObservationRequest(BaseModel):
    source_platform: str = Field(min_length=1, max_length=60)
    query: str = Field(min_length=1, max_length=600)
    observed_date: date
    geographic_context: str | None = Field(default=None, max_length=120)
    language: str | None = Field(default=None, max_length=20)
    was_mentioned: bool = False
    was_cited: bool = False
    cited_url: str | None = Field(default=None, max_length=2048)
    evidence: str | None = Field(default=None, max_length=4000)
    limitations: str | None = Field(default=None, max_length=1000)


# -------------------------------------------------------- Phase 10: revenue
class CommercialPerformanceOut(BaseModel):
    page_id: str
    page_url: str
    organic_sessions: int
    organic_conversions: int
    qualified_conversions: int
    conversion_rate: float | None
    revenue: float | None
    revenue_per_organic_session: float | None
    search_clicks: int
    search_impressions: int
    data_coverage_days: int


class ConversionEventOut(ApiModel):
    id: str
    site_id: str
    external_id: str
    source: str
    conversion_type: str
    is_qualified: bool
    occurred_at: datetime
    page_url: str | None
    page_id: str | None
    value: float | None
    currency: str | None
    created_at: datetime


class ConversionGoalMappingIn(BaseModel):
    source_event_name: str = Field(min_length=1, max_length=120)
    conversion_type: Literal["enquiry", "contact_form", "whatsapp", "phone", "qualified_lead", "booking", "purchase"]
    is_qualified: bool = False
    typical_value: float | None = None
    currency: str | None = Field(default=None, max_length=8)


class ConversionGoalMappingOut(ApiModel):
    id: str
    site_id: str
    source_event_name: str
    conversion_type: str
    is_qualified: bool
    typical_value: float | None
    currency: str | None


class ForecastRequest(BaseModel):
    conversion_rate: float | None = Field(default=None, ge=0, le=1)
    revenue_per_conversion: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=8)


class RevenueForecastOut(ApiModel):
    id: str
    site_id: str
    is_provisional: bool
    coverage: dict[str, Any]
    scenarios: dict[str, Any]
    assumptions: dict[str, Any]
    rule_version: str
    created_at: datetime


# -------------------------------------------------------------- Phase 11: agency
class LinkClientRequest(BaseModel):
    client_workspace_id: str


class AgencyClientOut(BaseModel):
    id: str
    client_workspace_id: str
    client_workspace_name: str
    status: str


class AgencyClientSummaryOut(BaseModel):
    workspace_id: str
    workspace_name: str
    site_count: int
    pending_opportunities: int
    active_experiments: int
    avg_technical_health: float | None
    connectors_connected: int
    last_activity_at: datetime | None


class AgencyDashboardOut(BaseModel):
    clients: list[AgencyClientSummaryOut]


class PlanOut(ApiModel):
    # Was a plain BaseModel - billing.py's list_plans calls
    # PlanOut.model_validate(plan) on a real Plan ORM row, which always
    # raised without from_attributes=True. Confirmed by actually calling
    # GET /billing/plans - the one real route the public /welcome
    # marketing page itself depends on for its Plans section.
    id: str
    code: str
    name: str
    monthly_price_cents: int | None
    currency: str
    limits: dict[str, Any]
    features: list[str]


class SubscriptionOut(BaseModel):
    plan_code: str | None
    status: str
    current_period_end: datetime | None
    cancel_at_period_end: bool


class CheckoutSessionOut(BaseModel):
    checkout_url: str


class UsageMetricOut(BaseModel):
    metric: str
    count: int
    limit: int | None


class MarketplaceEntryOut(BaseModel):
    provider: str
    display_name: str
    category: str
    status: Literal["available", "connected", "configuration_required", "contract_tested", "live_tested", "planned"]
    description: str
    docs_url: str | None = None
