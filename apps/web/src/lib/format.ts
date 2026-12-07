/**
 * Formatting helpers.
 *
 * The central rule: `null` and `undefined` mean "no data" and render as an
 * em dash, never as `0`. A metric that genuinely is zero renders as `0`.
 */

export const NO_DATA = "—";

const integer = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const oneDecimal = new Intl.NumberFormat("en-GB", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  return integer.format(value);
}

export function formatCompact(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  if (Math.abs(value) < 1000) return integer.format(value);
  return new Intl.NumberFormat("en-GB", { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

/** A ratio in 0..1 rendered as a percentage, e.g. 0.0342 -> "3.42%". */
export function formatRate(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  return `${(value * 100).toFixed(digits)}%`;
}

export function formatPosition(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  return oneDecimal.format(value);
}

/** A relative change expressed as a fraction, e.g. 0.12 -> "+12.0%". */
export function formatRelativeChange(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  const pct = value * 100;
  const sign = pct > 0 ? "+" : "";
  return `${sign}${oneDecimal.format(pct)}%`;
}

/** An absolute change already in percentage points, e.g. 1.8 -> "+1.8pp". */
export function formatPointChange(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  const sign = value > 0 ? "+" : "";
  return `${sign}${oneDecimal.format(value)}pp`;
}

/** Average position: lower is better, so the sign is inverted for display. */
export function formatPositionChange(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  const sign = value > 0 ? "+" : "";
  return `${sign}${oneDecimal.format(value)}`;
}

export function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return NO_DATA;
  return String(Math.round(value));
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return NO_DATA;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return NO_DATA;
  return date.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" });
}

export function formatShortDate(value: string | null | undefined): string {
  if (!value) return NO_DATA;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return NO_DATA;
  return date.toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return NO_DATA;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return NO_DATA;
  return date.toLocaleString("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatRelativeTime(value: string | null | undefined): string {
  if (!value) return NO_DATA;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return NO_DATA;
  const seconds = Math.round((date.getTime() - Date.now()) / 1000);
  const divisions: [number, Intl.RelativeTimeFormatUnit][] = [
    [60, "second"],
    [60, "minute"],
    [24, "hour"],
    [7, "day"],
    [4.35, "week"],
    [12, "month"],
    [Number.POSITIVE_INFINITY, "year"],
  ];
  const formatter = new Intl.RelativeTimeFormat("en-GB", { numeric: "auto" });
  let duration = seconds;
  for (const [amount, unit] of divisions) {
    if (Math.abs(duration) < amount) {
      return formatter.format(Math.round(duration), unit);
    }
    duration /= amount;
  }
  return formatDate(value);
}

export function formatDateRange(start: string | null, end: string | null): string {
  if (!start || !end) return NO_DATA;
  return `${formatShortDate(start)} – ${formatDate(end)}`;
}

export function truncate(value: string | null | undefined, length: number): string {
  if (!value) return NO_DATA;
  return value.length <= length ? value : `${value.slice(0, length - 1)}…`;
}

/** Strip the origin so tables show a readable path. */
export function pathOf(url: string | null | undefined): string {
  if (!url) return NO_DATA;
  try {
    const parsed = new URL(url);
    return `${parsed.pathname}${parsed.search}` || "/";
  } catch {
    return url;
  }
}

export function humanise(value: string | null | undefined): string {
  if (!value) return NO_DATA;
  const spaced = value.replace(/[_.]+/g, " ").trim();
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function sourceLabel(source: string | null | undefined): string {
  switch (source) {
    case "gsc_api":
      return "Search Console API";
    case "gsc_csv":
      return "Search Console CSV import";
    case "fixture":
      return "Synthetic demo data";
    case "live_crawl":
      return "RankSEO crawl";
    default:
      return humanise(source);
  }
}

export function grainLabel(grain: string | null | undefined): string {
  switch (grain) {
    case "site_daily":
      return "site totals, daily";
    case "page_daily":
      return "per page, daily";
    case "page_query_daily":
      return "per page and query, daily";
    case "aggregate_period":
      return "period totals (not daily)";
    default:
      return humanise(grain);
  }
}

export function opportunityTypeLabel(type: string): string {
  switch (type) {
    case "high_impressions_low_ctr":
      return "Low CTR";
    case "near_page_one":
      return "Near page one";
    case "rising_demand":
      return "Rising demand";
    case "declining_performance":
      return "Declining";
    case "missing_metadata":
      return "Missing metadata";
    case "duplicate_metadata":
      return "Duplicate metadata";
    case "potential_cannibalisation":
      return "Cannibalisation";
    default:
      return humanise(type);
  }
}

export function intentLabel(intent: string): string {
  return humanise(intent);
}

const STRATEGY_LABELS: Record<string, string> = {
  primary_keyword_alignment: "Primary keyword",
  commercial_intent_alignment: "Commercial intent",
  geographic_relevance: "Geographic relevance",
  benefit_driven: "Benefit-driven",
  brand_led: "Brand-led",
  query_cluster_alignment: "Query cluster alignment",
  seasonal_relevance: "Seasonal relevance",
  ctr_opportunity_optimisation: "CTR opportunity",
  verified_price_or_offer: "Verified offer",
  search_intent_clarification: "Intent clarification",
};

export function strategyLabel(strategy: string): string {
  return STRATEGY_LABELS[strategy] ?? humanise(strategy);
}

const RECOMMENDATION_STATUS_TONE: Record<
  string,
  "neutral" | "accent" | "positive" | "negative" | "caution"
> = {
  detected: "neutral",
  candidate_generated: "neutral",
  validated: "neutral",
  under_review: "accent",
  approved: "positive",
  scheduled: "accent",
  published: "positive",
  measuring: "accent",
  retained: "positive",
  rollback: "caution",
  rejected: "negative",
  cancelled: "neutral",
  failed: "negative",
  superseded: "neutral",
};

export function recommendationStatusTone(
  status: string,
): "neutral" | "accent" | "positive" | "negative" | "caution" {
  return RECOMMENDATION_STATUS_TONE[status] ?? "neutral";
}

const EXPERIMENT_DECISION_TONE: Record<string, "neutral" | "accent" | "positive" | "negative" | "caution"> = {
  improved: "positive",
  declined: "negative",
  no_meaningful_difference: "neutral",
  insufficient_evidence: "neutral",
  experiment_compromised: "caution",
  continue_monitoring: "accent",
};

export function experimentDecisionTone(decision: string): "neutral" | "accent" | "positive" | "negative" | "caution" {
  return EXPERIMENT_DECISION_TONE[decision] ?? "neutral";
}

const EXPERIMENT_STATUS_TONE: Record<string, "neutral" | "accent" | "positive" | "negative" | "caution"> = {
  measuring: "accent",
  evaluated: "accent",
  concluded: "positive",
  compromised: "caution",
  cancelled: "neutral",
};

export function experimentStatusTone(status: string): "neutral" | "accent" | "positive" | "negative" | "caution" {
  return EXPERIMENT_STATUS_TONE[status] ?? "neutral";
}

const TECHNICAL_SEVERITY_TONE: Record<string, "neutral" | "accent" | "positive" | "negative" | "caution"> = {
  critical: "negative",
  high: "negative",
  medium: "caution",
  low: "neutral",
  info: "neutral",
};

export function technicalSeverityTone(severity: string): "neutral" | "accent" | "positive" | "negative" | "caution" {
  return TECHNICAL_SEVERITY_TONE[severity] ?? "neutral";
}

const TECHNICAL_ISSUE_STATUS_TONE: Record<string, "neutral" | "accent" | "positive" | "negative" | "caution"> = {
  detected: "caution",
  reviewed: "accent",
  fix_proposed: "accent",
  approved: "accent",
  applied: "accent",
  verified: "accent",
  resolved: "positive",
  false_positive: "neutral",
  accepted_risk: "neutral",
  deferred: "neutral",
  failed_remediation: "negative",
};

export function technicalIssueStatusTone(status: string): "neutral" | "accent" | "positive" | "negative" | "caution" {
  return TECHNICAL_ISSUE_STATUS_TONE[status] ?? "neutral";
}

/** Lower average position is better, so a negative delta is an improvement. */
export function changeTone(
  value: number | null | undefined,
  { inverted = false }: { inverted?: boolean } = {},
): "positive" | "negative" | "neutral" {
  if (value === null || value === undefined || Number.isNaN(value) || value === 0) return "neutral";
  const improved = inverted ? value < 0 : value > 0;
  return improved ? "positive" : "negative";
}
