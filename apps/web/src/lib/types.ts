/** Response types mirroring the API's pydantic schemas (apps/api/rankseo/schemas.py). */

export type Role = "owner" | "editor" | "viewer";
export type WorkspaceKind = "live" | "demo";
export type DataSource = "gsc_api" | "gsc_csv" | "fixture" | "live_crawl";
export type OpportunityStatus = "new" | "reviewing" | "accepted" | "dismissed" | "deferred";

export interface ApiErrorBody {
  error: { code: string; message: string; field?: string | null; hint?: string | null };
  request_id?: string | null;
}

export interface PageMeta {
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  sort: string | null;
  order: "asc" | "desc" | null;
}

export interface Paginated<T> {
  items: T[];
  meta: PageMeta;
}

export interface DataProvenance {
  source: string;
  is_demo_data: boolean;
  grain: string | null;
  period_start: string | null;
  period_end: string | null;
  final_through: string | null;
  rows: number | null;
  caveats: string[];
}

export interface User {
  id: string;
  email: string;
  full_name: string | null;
  is_platform_admin: boolean;
  last_login_at: string | null;
}

export interface Workspace {
  id: string;
  name: string;
  slug: string;
  kind: WorkspaceKind;
  created_at: string;
  role: Role | null;
  site_count: number | null;
}

export interface Membership {
  id: string;
  workspace_id: string;
  user_id: string;
  role: Role;
  created_at: string;
  user_email: string | null;
  user_name: string | null;
  initial_password?: string | null;
}

export interface Session {
  user: User;
  workspaces: Workspace[];
  csrf_token: string;
  expires_at: string;
}

export interface Site {
  id: string;
  workspace_id: string;
  name: string;
  origin: string;
  url_prefix: string;
  property_kind: "url_prefix" | "domain";
  is_verified: boolean;
  verified_at: string | null;
  verification_method: string | null;
  authorisation_confirmed: boolean;
  is_fixture_origin: boolean;
  gsc_property_id: string | null;
  crawl_max_pages: number | null;
  crawl_requests_per_second: number | null;
  created_at: string;
  page_count: number | null;
  last_crawl_at: string | null;
  has_search_data: boolean | null;
}

export interface BusinessProfile {
  id: string;
  site_id: string;
  business_name: string;
  category: string | null;
  locale: string;
  brand_terms: string[];
  served_countries: string[];
  served_cities: string[];
  served_services: string[];
  excluded_locations: string[];
  excluded_services: string[];
  synonyms: Record<string, string[]>;
  brand_constraints: string | null;
  conversion_goals: string[];
  scoring_settings: Record<string, unknown>;
  updated_at: string;
}

export interface VerificationInstructions {
  method: "well_known" | "dns_txt" | "google_property";
  token: string;
  expected_value: string;
  location: string;
  instructions: string;
  expires_at: string;
  status: string;
  last_error: string | null;
}

export interface CrawlRun {
  id: string;
  site_id: string;
  status: string;
  trigger: string;
  max_pages: number;
  max_depth: number;
  requests_per_second: number;
  pages_discovered: number;
  pages_fetched: number;
  pages_failed: number;
  pages_blocked: number;
  issues_summary: {
    issues?: Record<string, number>;
    notes?: string[];
    sitemaps_read?: number;
    sitemap_urls?: number;
    robots_present?: boolean;
    robots_blocked?: number;
  };
  error: string | null;
  started_at: string;
  finished_at: string | null;
  data_source: string;
  job_run_id: string | null;
  job_progress: number | null;
  job_message: string | null;
}

export interface PageRow {
  id: string;
  site_id: string;
  url: string;
  url_path: string;
  final_url: string | null;
  status_code: number | null;
  response_time_ms: number | null;
  title: string | null;
  meta_description: string | null;
  h1: string | null;
  canonical_url: string | null;
  robots_meta: string | null;
  x_robots_tag: string | null;
  word_count: number | null;
  internal_link_count: number;
  inbound_internal_links: number;
  has_json_ld: boolean;
  json_ld_valid: boolean | null;
  json_ld_types: string[];
  crawl_eligible: boolean;
  crawl_block_reason: string | null;
  inferred_indexable: boolean | null;
  indexability_reasons: string[];
  google_index_status: string;
  is_canonical_self: boolean | null;
  issues: string[];
  depth: number;
  discovered_via: string | null;
  first_seen_at: string;
  last_crawled_at: string | null;
  is_active: boolean;
  data_source: string;
  clicks_28d: number | null;
  impressions_28d: number | null;
  ctr_28d: number | null;
  avg_position_28d: number | null;
}

export interface PageSnapshot {
  id: string;
  page_id: string;
  crawl_run_id: string;
  captured_at: string;
  status_code: number | null;
  response_time_ms: number | null;
  title: string | null;
  meta_description: string | null;
  h1: string | null;
  canonical_url: string | null;
  robots_meta: string | null;
  word_count: number | null;
  content_fingerprint: string | null;
  issues: string[];
  inferred_indexable: boolean | null;
  indexability_reasons: string[];
  data_source: string;
}

export interface QueryRowSummary {
  query: string;
  clicks: number;
  impressions: number;
  ctr: number | null;
  avg_position: number | null;
}

export interface PageDetail {
  page: PageRow;
  snapshots: PageSnapshot[];
  headings: Record<string, string[]>;
  visible_text_excerpt: string | null;
  redirect_chain: string[];
  top_queries: QueryRowSummary[];
  provenance: DataProvenance;
}

export interface MetricBlock {
  clicks: number;
  impressions: number;
  ctr: number | null;
  avg_position: number | null;
  days_covered: number | null;
}

export interface MetricComparison {
  current: MetricBlock;
  prior: MetricBlock | null;
  clicks_change: number | null;
  impressions_change: number | null;
  ctr_change_pp: number | null;
  position_change: number | null;
}

export interface TimeseriesPoint {
  date: string;
  clicks: number;
  impressions: number;
  ctr: number | null;
  avg_position: number | null;
  is_final: boolean;
}

export interface Windows {
  current_start: string;
  current_end: string;
  prior_start: string;
  prior_end: string;
  days: number;
  final_through: string;
  is_complete: boolean;
  note: string;
}

export interface DimensionRow {
  [key: string]: string | number | null | undefined;
  clicks: number;
  impressions: number;
  ctr: number | null;
  avg_position: number | null;
  prior_clicks?: number;
  prior_impressions?: number;
  prior_ctr?: number | null;
  prior_avg_position?: number | null;
  clicks_change?: number | null;
  impressions_change?: number | null;
  ctr_change_pp?: number | null;
}

export interface SearchAnalytics {
  totals: MetricComparison;
  timeseries: TimeseriesPoint[];
  rows: DimensionRow[];
  meta: PageMeta;
  provenance: DataProvenance;
  windows: Windows;
}

export interface ImportPreview {
  shape: string;
  grain: string;
  dimensions: string[];
  rows_received: number;
  rows_accepted: number;
  rows_rejected: number;
  rejections: Record<string, number>;
  rejection_samples: { line: number; reason: string; row: Record<string, string> }[];
  preview: Record<string, string | number | null>[];
  detected_columns: Record<string, string>;
  period_start: string | null;
  period_end: string | null;
  notes: string[];
  staging_token: string | null;
}

export interface SearchImport {
  id: string;
  site_id: string;
  source: string;
  grain: string;
  status: string;
  filename: string | null;
  property_id: string | null;
  period_start: string | null;
  period_end: string | null;
  rows_received: number;
  rows_accepted: number;
  rows_rejected: number;
  rows_duplicate: number;
  is_aggregate_period: boolean;
  coverage_notes: string | null;
  rejection_report: Record<string, unknown>;
  created_at: string;
  finished_at: string | null;
}

export interface CoverageEntry {
  source: string;
  has_data: boolean;
  earliest_date?: string | null;
  latest_date?: string | null;
  final_through_date?: string | null;
  last_run_at?: string | null;
  last_error?: string | null;
}

export interface SearchCoverage {
  daily: CoverageEntry[];
  aggregate_period: {
    dimension: string;
    rows: number;
    period_start: string | null;
    period_end: string | null;
    note: string;
  }[];
  final_data_lag_days: number;
  caveats: string[];
}

export interface IntegrationStatus {
  provider: string;
  configured: boolean;
  status: string;
  external_account: string | null;
  scopes: string[];
  available_properties: string[];
  connected_at: string | null;
  last_sync_at: string | null;
  last_error: string | null;
  coverage: {
    site_id: string;
    site_name: string;
    gsc_property_id: string | null;
    sources: CoverageEntry[];
  }[];
  setup_hint: string | null;
}

export interface Cluster {
  id: string;
  site_id: string;
  cluster_key: string;
  label: string;
  intent: string;
  intent_confidence: number;
  is_branded: boolean | null;
  head_terms: string[];
  geo_terms: string[];
  service_terms: string[];
  query_count: number;
  clicks: number;
  impressions: number;
  ctr: number | null;
  avg_position: number | null;
  is_excluded: boolean;
  exclusion_reasons: string[];
  window_start: string | null;
  window_end: string | null;
  rule_version: string;
  data_source: string;
}

export interface ClusterMember {
  id: string;
  query: string;
  query_normalised: string;
  similarity: number;
  clicks: number;
  impressions: number;
  assignment: string;
}

export interface ClusterDetail {
  cluster: Cluster;
  members: ClusterMember[];
  pages: {
    page_url: string;
    clicks: number;
    impressions: number;
    ctr: number | null;
    avg_position: number | null;
  }[];
  provenance: DataProvenance;
}

export interface ScoreComponent {
  name: string;
  value: number | null;
  weight: number;
  contribution: number | null;
  evidence: Record<string, unknown>;
  note: string;
}

export interface ScoreBreakdown {
  score?: number | null;
  display?: number | null;
  weights_version?: string;
  coverage?: number;
  is_provisional?: boolean;
  confidence?: string;
  is_excluded?: boolean;
  exclusion_reasons?: string[];
  reason_codes?: string[];
  components?: Record<string, ScoreComponent>;
  explanation?: string;
  note?: string;
}

export interface Opportunity {
  id: string;
  site_id: string;
  type: string;
  kind: "opportunity" | "diagnosis";
  status: OpportunityStatus;
  title: string;
  page_id: string | null;
  page_url: string | null;
  cluster_id: string | null;
  cluster_label: string | null;
  recommended_action: string;
  recommendation_detail: string | null;
  reason_codes: string[];
  explanation: string;
  score: number | null;
  score_display: number | null;
  is_provisional: boolean;
  confidence: string;
  clicks: number;
  impressions: number;
  ctr: number | null;
  avg_position: number | null;
  baseline_ctr: number | null;
  baseline_sample: number | null;
  incremental_clicks_estimate: number | null;
  trend_change_pct: number | null;
  requires_review: boolean;
  is_excluded: boolean;
  exclusion_reasons: string[];
  status_note: string | null;
  status_changed_at: string | null;
  owner_user_id: string | null;
  reopen_count: number;
  rule_version: string;
  window_start: string | null;
  window_end: string | null;
  data_source: string;
  created_at: string;
  updated_at: string;
}

export interface OpportunityEvidence {
  id: string;
  kind: string;
  label: string;
  value: Record<string, unknown>;
  source: string;
  observed_from: string | null;
  observed_to: string | null;
  created_at: string;
}

export interface OpportunityDetail {
  opportunity: Opportunity;
  evidence: OpportunityEvidence[];
  score_components: ScoreBreakdown;
  coverage: Record<string, unknown>;
  page: PageRow | null;
  cluster: Cluster | null;
  provenance: DataProvenance;
}

export interface OpportunityRun {
  id: string;
  site_id: string;
  status: string;
  trigger: string;
  rule_version: string;
  weights: Record<string, number>;
  window_days: number;
  current_window_start: string | null;
  current_window_end: string | null;
  prior_window_start: string | null;
  prior_window_end: string | null;
  clusters_built: number;
  opportunities_created: number;
  opportunities_updated: number;
  opportunities_closed: number;
  excluded_count: number;
  coverage: Record<string, unknown>;
  data_source: string;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface ExcludedQuery {
  id: string;
  query: string;
  cluster_label: string | null;
  impressions: number;
  clicks: number;
  reasons: string[];
  matched_terms: string[];
  created_at: string;
}

export interface Job {
  id: string;
  workspace_id: string;
  site_id: string | null;
  kind: string;
  status: string;
  progress: number;
  progress_message: string | null;
  attempts: number;
  max_attempts: number;
  error: string | null;
  result: Record<string, unknown>;
  queued_at: string;
  started_at: string | null;
  finished_at: string | null;
  cancel_requested_at: string | null;
}

export interface AuditEvent {
  id: string;
  workspace_id: string | null;
  actor_user_id: string | null;
  actor_email: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  summary: string | null;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export interface OverviewCard {
  key: string;
  label: string;
  value: number | null;
  unit: string | null;
  change: number | null;
  change_unit: string | null;
  note: string | null;
}

export interface Overview {
  site: Site;
  cards: OverviewCard[];
  timeseries: TimeseriesPoint[];
  top_pages: {
    page_url: string;
    clicks: number;
    impressions: number;
    ctr: number | null;
    avg_position: number | null;
  }[];
  top_queries: QueryRowSummary[];
  opportunity_summary: {
    by_status: Record<string, number>;
    by_kind: Record<string, number>;
    excluded_queries: number;
    top: {
      id: string;
      title: string;
      type: string;
      score: number | null;
      confidence: string;
      page_url: string | null;
      cluster_label: string | null;
      impressions: number;
      ctr: number | null;
    }[];
  };
  crawl_summary: {
    pages_active: number;
    last_crawl_status: string | null;
    last_crawl_finished_at: string | null;
    pages_fetched: number;
    issues: Record<string, number>;
  };
  provenance: DataProvenance;
  windows: Windows;
}

export interface CrawlSummary {
  pages_active: number;
  pages_inferred_indexable: number;
  issue_counts: Record<string, number>;
  last_crawl: CrawlRun | null;
  stale: boolean;
}

export interface ScoringSettings {
  rule_version: string;
  weights: Record<string, number>;
  thresholds: Record<string, number>;
  threshold_defaults: Record<string, number>;
  documentation: string;
  notes: string[];
}

export interface OpportunitySummary {
  by_status: Record<string, number>;
  by_kind: Record<string, number>;
  by_type: Record<string, number>;
  excluded_queries: number;
  incremental_clicks_estimate_total: number;
  incremental_clicks_caveat: string;
  latest_run: OpportunityRun | null;
}

export interface Health {
  status: string;
  version: string;
  environment: string;
  database: string;
  migrations_applied: boolean | null;
  worker_queue: Record<string, number> | null;
  checks: Record<string, unknown>;
}

/* ====================================================================== */
/* Batch 2 — Phase 4: adaptive SEO metadata engine                         */
/* ====================================================================== */

export type RecommendationStatus =
  | "detected"
  | "candidate_generated"
  | "validated"
  | "under_review"
  | "approved"
  | "scheduled"
  | "published"
  | "measuring"
  | "retained"
  | "rollback"
  | "rejected"
  | "cancelled"
  | "failed"
  | "superseded";

export interface PageProfile {
  page_id: string;
  site_id: string;
  canonical_url: string | null;
  page_category: string;
  primary_intent: string | null;
  primary_intent_confidence: number | null;
  secondary_intents: string[];
  cluster_ids: string[];
  cluster_labels: string[];
  clicks_28d: number;
  impressions_28d: number;
  ctr_28d: number | null;
  avg_position_28d: number | null;
  business_relevance: number | null;
  business_name: string | null;
  business_category: string | null;
  served_locations: string[];
  excluded_locations: string[];
  served_services: string[];
  excluded_services: string[];
  brand_terms: string[];
  brand_constraints: string | null;
  verified_facts: Record<string, unknown>;
  optimisation_status: string;
  previous_metadata_version_count: number;
  previous_outcomes: string[];
  is_eligible: boolean;
  ineligibility_reasons: string[];
  evidence_through: string | null;
  evidence_sources: string[];
  computed_at: string;
}

export interface MetadataCandidateValidation {
  id: string;
  rule_code: string;
  severity: "hard_failure" | "warning" | "info";
  passed: boolean;
  message: string;
}

export interface MetadataCandidate {
  id: string;
  page_id: string;
  opportunity_id: string | null;
  cluster_id: string | null;
  strategy: string;
  title: string;
  description: string;
  rationale: string;
  score: number | null;
  score_display: number | null;
  score_components: ScoreBreakdown;
  confidence: string;
  hard_failures: string[];
  warnings: string[];
  status: string;
  rule_version: string;
  title_pixel_width_estimate: number | null;
  description_pixel_width_estimate: number | null;
  validations: MetadataCandidateValidation[];
}

export interface OptimisationApprovalEntry {
  id: string;
  actor_user_id: string | null;
  action: string;
  previous_status: string;
  new_status: string;
  note: string | null;
  created_at: string;
}

export interface OptimisationRecommendation {
  id: string;
  site_id: string;
  page_id: string;
  opportunity_id: string | null;
  cluster_id: string | null;
  selected_candidate_id: string | null;
  alternative_candidate_ids: string[];
  existing_title: string | null;
  existing_description: string | null;
  reason: string;
  business_relevance: number | null;
  expected_opportunity: Record<string, unknown>;
  supporting_data: Record<string, unknown>;
  quality_score: number | null;
  risk_assessment: { level?: string; factors?: string[] };
  recommended_duration_days: number;
  status: RecommendationStatus;
  status_note: string | null;
  status_changed_at: string | null;
  revalidated_at: string | null;
  revalidation_passed: boolean | null;
  deployment_version_id: string | null;
  experiment_id: string | null;
  rule_version: string;
  scheduled_for: string | null;
  created_at: string;
  updated_at: string;
  page_url: string | null;
  page_path: string | null;
}

export interface OptimisationRecommendationDetail {
  recommendation: OptimisationRecommendation;
  selected_candidate: MetadataCandidate | null;
  alternative_candidates: MetadataCandidate[];
  approvals: OptimisationApprovalEntry[];
  profile: PageProfile | null;
}

export interface OptimisationSummary {
  by_status: Record<string, number>;
  needs_review: number;
  average_quality_score: number | null;
  recent_generation_jobs: Record<string, unknown>[];
}

export interface MetadataScoringSettings {
  rule_version: string;
  weights: Record<string, number>;
  documentation: string;
  notes: string[];
}

// ===========================================================================
// Batch 2 — Phase 5: embedded website optimisation connector
// ===========================================================================
export type PublishingPolicyMode = "monitor_only" | "approval_required" | "policy_based_automation";

export interface ConnectorInstallation {
  id: string;
  site_id: string;
  framework: string;
  status: string;
  publishing_enabled: boolean;
  signing_public_key: string;
  current_manifest_version: number;
  last_heartbeat_at: string | null;
  last_sync_at: string | null;
  emergency_freeze: boolean;
  created_at: string;
}

export interface ConnectorCredential {
  id: string;
  label: string;
  scopes: string[];
  token_prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  expires_at: string | null;
}

export interface ConnectorCredentialCreated {
  credential: ConnectorCredential;
  token: string;
}

export interface PublishingPolicy {
  mode: PublishingPolicyMode;
  min_quality_score: number;
  min_evidence_confidence: "low" | "medium" | "high";
  approved_url_patterns: string[];
  excluded_url_patterns: string[];
  protected_path_patterns: string[];
  max_changes_per_period: number;
  period_days: number;
  min_interval_days_between_changes: number;
  experiment_eligible_only: boolean;
  emergency_freeze: boolean;
}

export interface MetadataVersion {
  id: string;
  page_id: string;
  page_url: string;
  recommendation_id: string | null;
  version_number: number;
  previous_title: string | null;
  previous_description: string | null;
  published_title: string;
  published_description: string;
  approved_at: string | null;
  deployed_at: string | null;
  acknowledged_at: string | null;
  verified_at: string | null;
  state: string;
  is_rollback: boolean;
  google_index_status: string;
  verification_result: Record<string, unknown>;
}

export interface DeploymentEvent {
  id: string;
  event_type: string;
  version_number: number | null;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface DeploymentVerificationResult {
  id: string;
  checked_at: string;
  http_status: number | null;
  observed_title: string | null;
  observed_description: string | null;
  title_matches: boolean | null;
  description_matches: boolean | null;
  canonical_unchanged: boolean | null;
  robots_unchanged: boolean | null;
  duplicate_or_conflicting: boolean;
  passed: boolean;
  issues: string[];
  error: string | null;
}

export interface PublishResult {
  metadata_version: MetadataVersion;
  manifest_version: number;
  policy_allowed: boolean;
  policy_reasons: string[];
}

// ===========================================================================
// Batch 2 — Phase 6: experimentation and continuous learning
// ===========================================================================
export type ExperimentDecision =
  | "improved"
  | "declined"
  | "no_meaningful_difference"
  | "insufficient_evidence"
  | "experiment_compromised"
  | "continue_monitoring";

export type ExperimentStatus = "measuring" | "evaluated" | "concluded" | "compromised" | "cancelled";

export interface ExperimentEvaluation {
  id: string;
  decision: ExperimentDecision;
  effect_size: number | null;
  z_score: number | null;
  confidence: string;
  contamination_flags: string[];
  evidence: Record<string, unknown>;
  rule_version: string;
  proposed_action: string | null;
  action_status: "pending" | "applied" | "dismissed";
  action_note: string | null;
  action_applied_at: string | null;
  created_at: string;
}

export interface Experiment {
  id: string;
  site_id: string;
  page_id: string;
  page_url: string | null;
  recommendation_id: string | null;
  metadata_version_id: string | null;
  experiment_type: string;
  mode: "controlled_group" | "single_page_observational";
  status: ExperimentStatus;
  baseline_start: string;
  baseline_end: string;
  observation_start: string;
  observation_end: string;
  observation_days: number;
  consecutive_non_improved_count: number;
  concluded_at: string | null;
  created_at: string;
  updated_at: string;
  latest_evaluation: ExperimentEvaluation | null;
}

export interface LearningRecord {
  id: string;
  site_id: string;
  dimension_type: "strategy" | "page_category";
  dimension_key: string;
  improved_count: number;
  declined_count: number;
  no_effect_count: number;
  compromised_count: number;
  preference_score: number;
  confidence: string;
  updated_at: string;
}

// ------------------------------------------------------- Phase 7: technical SEO
export type TechnicalIssueStatus =
  | "detected" | "reviewed" | "fix_proposed" | "approved" | "applied" | "verified"
  | "resolved" | "false_positive" | "accepted_risk" | "deferred" | "failed_remediation";

export interface TechnicalIssue {
  id: string;
  site_id: string;
  rule_id: string;
  rule_version: string;
  category: string;
  severity: "critical" | "high" | "medium" | "low" | "info";
  confidence: string;
  title: string;
  page_id: string | null;
  page_url: string | null;
  affected_page_ids: string[];
  affected_page_count: number;
  evidence: Record<string, unknown>;
  remediation: string;
  automation_eligible: boolean;
  requires_verification: boolean;
  status: TechnicalIssueStatus;
  status_note: string | null;
  assigned_user_id: string | null;
  first_detected_at: string;
  last_detected_at: string;
  resolved_at: string | null;
  reopen_count: number;
  created_at: string;
  updated_at: string;
}

export interface TechnicalAuditRun {
  id: string;
  site_id: string;
  status: string;
  trigger: string;
  rule_version: string;
  pages_evaluated: number;
  issues_detected: number;
  issues_new: number;
  issues_reopened: number;
  issues_auto_resolved: number;
  coverage: Record<string, unknown>;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface TechnicalHealthCategory {
  score: number;
  deduction: number;
  open_issue_count: number;
  weight: number;
}

export interface TechnicalHealth {
  overall_score: number | null;
  categories: Record<string, TechnicalHealthCategory>;
  coverage: Record<string, unknown>;
  is_provisional: boolean;
  rule_version: string;
  history: { created_at: string; overall_score: number | null }[];
}

// -------------------------------------------------------- Phase 8: content intelligence
export type ContentGapStatus = "new" | "reviewing" | "drafted" | "dismissed";

export interface ContentGapBrief {
  id: string;
  site_id: string;
  page_id: string;
  page_url: string;
  cluster_id: string;
  cluster_label: string;
  intent: string;
  title: string;
  existing_coverage_summary: string;
  coverage_score: number;
  missing_terms: string[];
  missing_questions: string[];
  suggested_headings: string[];
  relevant_business_facts: string[];
  suggested_internal_link_page_ids: string[];
  priority: number;
  confidence: string;
  evidence: Record<string, unknown>;
  status: ContentGapStatus;
  status_note: string | null;
  rule_version: string;
  created_at: string;
  updated_at: string;
}

export type LinkRecommendationStatus = "new" | "reviewing" | "accepted" | "dismissed";

export interface InternalLinkRecommendation {
  id: string;
  site_id: string;
  source_page_id: string;
  source_page_url: string;
  destination_page_id: string;
  destination_page_url: string;
  suggested_anchor_text: string;
  reason: string;
  topic_similarity: number;
  business_relevance: number;
  estimated_benefit: number;
  confidence: string;
  existing_link_status: string;
  status: LinkRecommendationStatus;
  status_note: string | null;
  rule_version: string;
  created_at: string;
  updated_at: string;
}

export interface LinkGraphStats {
  page_count: number;
  orphan_candidates: number;
  avg_inbound_links: number;
  max_depth: number;
}

// --------------------------------------------------------------- Phase 9: competitors
export interface CompetitorDomain {
  id: string;
  site_id: string;
  name: string;
  domain: string;
  geographic_markets: string[];
  business_category: string | null;
  relevant_services: string[];
  monitoring_scope: string[];
  notes: string | null;
  monitoring_frequency: "manual" | "daily" | "weekly";
  is_active: boolean;
  last_monitored_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CompetitorPageSnapshot {
  id: string;
  competitor_id: string;
  url: string;
  fetched_at: string;
  status_code: number | null;
  title: string | null;
  meta_description: string | null;
  word_count: number | null;
  changed_from_previous: boolean;
  error: string | null;
}

// -------------------------------------------------------------- Phase 9: geographic
export interface BusinessLocation {
  id: string;
  site_id: string;
  name: string;
  address_line1: string | null;
  address_line2: string | null;
  city: string;
  region: string | null;
  country: string;
  postal_code: string | null;
  phone: string | null;
  is_physical: boolean;
  verified: boolean;
  location_page_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface GeographicEntity {
  id: string;
  site_id: string;
  name: string;
  is_served: boolean;
  is_excluded: boolean;
  observed_impressions: number;
  observed_clicks: number;
  has_location_page: boolean;
  matched_page_id: string | null;
  last_evaluated_at: string;
}

export interface LocalSeoAssessment {
  id: string;
  site_id: string;
  overall_score: number | null;
  name_consistency_score: number | null;
  address_consistency_score: number | null;
  contact_consistency_score: number | null;
  completeness_score: number | null;
  issues: string[];
  evidence: Record<string, unknown>;
  rule_version: string;
  created_at: string;
}

// --------------------------------------------------------- Phase 9: AI search / GEO-AEO
export interface GeoAeoReadiness {
  id: string;
  site_id: string;
  overall_score: number | null;
  component_scores: Record<string, number | null>;
  coverage: Record<string, unknown>;
  is_provisional: boolean;
  rule_version: string;
  created_at: string;
}

export interface AiVisibilityObservation {
  id: string;
  site_id: string;
  source_platform: string;
  query: string;
  observed_date: string;
  geographic_context: string | null;
  language: string | null;
  was_mentioned: boolean;
  was_cited: boolean;
  cited_url: string | null;
  evidence: string | null;
  limitations: string | null;
  created_at: string;
}

// -------------------------------------------------------------------- Phase 10: revenue
export interface CommercialPerformance {
  page_id: string;
  page_url: string;
  organic_sessions: number;
  organic_conversions: number;
  qualified_conversions: number;
  conversion_rate: number | null;
  revenue: number | null;
  revenue_per_organic_session: number | null;
  search_clicks: number;
  search_impressions: number;
  data_coverage_days: number;
}

export interface RevenueForecast {
  id: string;
  site_id: string;
  is_provisional: boolean;
  coverage: Record<string, unknown>;
  scenarios: Record<string, { projected_clicks: number; projected_conversions: number | null; projected_revenue: number | null; confidence: string; currency: string | null }>;
  assumptions: Record<string, unknown>;
  rule_version: string;
  created_at: string;
}

export interface ConversionEvent {
  id: string;
  site_id: string;
  external_id: string;
  source: string;
  conversion_type: string;
  is_qualified: boolean;
  occurred_at: string;
  page_url: string | null;
  page_id: string | null;
  value: number | null;
  currency: string | null;
  created_at: string;
}

export interface Plan {
  id: string;
  code: string;
  name: string;
  monthly_price_cents: number | null;
  currency: string;
  limits: Record<string, number>;
  features: string[];
}
