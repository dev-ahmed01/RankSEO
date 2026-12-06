"use client";

import { useEffect, useMemo, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination, type SortState } from "@/components/ui/table";
import { api, buildQuery, fetcher, waitForJob } from "@/lib/api";
import {
  formatCount,
  formatDate,
  formatPosition,
  formatRate,
  formatRelativeChange,
  formatRelativeTime,
  formatScore,
  humanise,
  NO_DATA,
  opportunityTypeLabel,
  pathOf,
} from "@/lib/format";
import type {
  ExcludedQuery,
  Opportunity,
  OpportunityRun,
  OpportunitySummary,
  OpportunityStatus,
  Paginated,
} from "@/lib/types";
import { OpportunityDrawer } from "./opportunity-drawer";
import { ClusterExplorer } from "./cluster-explorer";

const LIMIT = 50;

const STATUS_TABS: { value: string; label: string }[] = [
  { value: "new,reviewing", label: "Open" },
  { value: "new", label: "New" },
  { value: "reviewing", label: "Reviewing" },
  { value: "accepted", label: "Accepted" },
  { value: "deferred", label: "Deferred" },
  { value: "dismissed", label: "Dismissed" },
  { value: "", label: "All" },
];

const TYPES = [
  "high_impressions_low_ctr",
  "near_page_one",
  "rising_demand",
  "declining_performance",
  "missing_metadata",
  "duplicate_metadata",
  "potential_cannibalisation",
];

type Tab = "opportunities" | "keywords" | "excluded";

export default function OpportunitiesPage() {
  const { activeSite, can, toast } = useApp();
  const [tab, setTab] = useState<Tab>("opportunities");
  const [status, setStatus] = useState("new,reviewing");
  const [typeFilter, setTypeFilter] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [minScore, setMinScore] = useState("");
  const [reviewOnly, setReviewOnly] = useState(false);
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState<SortState>({ sort: "score", order: "desc" });
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [openId, setOpenId] = useState<string | null>(null);
  const [runBusy, setRunBusy] = useState(false);
  const [runError, setRunError] = useState<unknown>(null);
  const [runProgress, setRunProgress] = useState<string | null>(null);
  const [bulkNote, setBulkNote] = useState("");

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const open = params.get("open");
    if (open) setOpenId(open);
    if (params.get("tab") === "excluded") setTab("excluded");
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebounced(search);
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const query = buildQuery({
    limit: LIMIT,
    offset,
    sort: sort.sort,
    order: sort.order,
    status: status || undefined,
    type: typeFilter || undefined,
    kind: kindFilter || undefined,
    min_score: minScore || undefined,
    requires_review: reviewOnly ? true : undefined,
    search: debounced || undefined,
  });

  const key = activeSite ? `/sites/${activeSite.id}/opportunities${query}` : null;
  const { data, error, isLoading, mutate } = useSWR<Paginated<Opportunity>>(key, fetcher, {
    revalidateOnFocus: false,
    keepPreviousData: true,
  });

  const summaryKey = activeSite ? `/sites/${activeSite.id}/opportunity-summary` : null;
  const summaryQuery = useSWR<OpportunitySummary>(summaryKey, fetcher, { revalidateOnFocus: false });

  const runsKey = activeSite ? `/sites/${activeSite.id}/opportunity-runs?limit=5` : null;
  const runsQuery = useSWR<OpportunityRun[]>(runsKey, fetcher, { revalidateOnFocus: false });

  const excludedKey =
    activeSite && tab === "excluded" ? `/sites/${activeSite.id}/excluded-queries?limit=100` : null;
  const excludedQuery = useSWR<Paginated<ExcludedQuery>>(excludedKey, fetcher, {
    revalidateOnFocus: false,
  });

  const latestRun = summaryQuery.data?.latest_run ?? runsQuery.data?.[0] ?? null;

  const selectedIds = useMemo(() => Array.from(selected), [selected]);

  async function runDetection() {
    if (!activeSite) return;
    setRunBusy(true);
    setRunError(null);
    setRunProgress("Queued");
    try {
      const response = await api.post<{ job_id: string }>(
        `/sites/${activeSite.id}/opportunity-runs?window_days=28`,
      );
      const outcome = await waitForJob(response.job_id, (job) =>
        setRunProgress(job.progress_message ?? job.status),
      );
      if (outcome.status === "succeeded") {
        toast({
          tone: "success",
          title: "Opportunity run finished",
          description: `${outcome.result.created ?? 0} new, ${outcome.result.updated ?? 0} updated, ${
            outcome.result.excluded_clusters ?? 0
          } clusters excluded`,
        });
      } else {
        toast({
          tone: "error",
          title: `Run ${outcome.status}`,
          description: outcome.error ?? undefined,
        });
      }
      await Promise.all([mutate(), summaryQuery.mutate(), runsQuery.mutate()]);
    } catch (caught) {
      setRunError(caught);
    } finally {
      setRunBusy(false);
      setRunProgress(null);
    }
  }

  async function bulkUpdate(nextStatus: OpportunityStatus) {
    if (!activeSite || selectedIds.length === 0) return;
    try {
      const result = await api.post<{ updated_count: number; skipped: { id: string; reason: string }[] }>(
        `/sites/${activeSite.id}/opportunities/bulk`,
        { ids: selectedIds, status: nextStatus, note: bulkNote || null },
      );
      toast({
        tone: result.updated_count > 0 ? "success" : "info",
        title: `${result.updated_count} updated`,
        description:
          result.skipped.length > 0
            ? `${result.skipped.length} skipped: ${result.skipped[0]?.reason}`
            : undefined,
      });
      setSelected(new Set());
      setBulkNote("");
      await Promise.all([mutate(), summaryQuery.mutate()]);
    } catch (caught) {
      setRunError(caught);
    }
  }

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Opportunities" />
        <Panel>
          <EmptyState title="Select a website" description="Choose a website from the switcher." />
        </Panel>
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Opportunities"
        description="Explained, scored opportunities from your own evidence. Business exclusions are enforced outside the score, so an excluded market can never be recommended however high its demand."
        meta={
          latestRun ? (
            <>
              <Badge tone="neutral">Rules {latestRun.rule_version}</Badge>
              <span className="text-2xs text-ink-subtle">
                Window {formatDate(latestRun.current_window_start)} –{" "}
                {formatDate(latestRun.current_window_end)} vs{" "}
                {formatDate(latestRun.prior_window_start)} – {formatDate(latestRun.prior_window_end)}
              </span>
              <span className="text-2xs text-ink-subtle">
                Last run {formatRelativeTime(latestRun.started_at)}
              </span>
            </>
          ) : undefined
        }
        actions={
          <Button variant="primary" onClick={runDetection} loading={runBusy} disabled={!can("editor")}>
            Run detection
          </Button>
        }
      />

      {runProgress ? (
        <Notice tone="info" className="mb-4" title="Detection running">
          {runProgress}
        </Notice>
      ) : null}
      {runError ? (
        <div className="mb-4">
          <InlineError error={runError} />
        </div>
      ) : null}

      {summaryQuery.data ? (
        <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <SummaryTile
            label="Open"
            value={formatCount(
              (summaryQuery.data.by_status.new ?? 0) + (summaryQuery.data.by_status.reviewing ?? 0),
            )}
          />
          <SummaryTile
            label="Accepted"
            value={formatCount(summaryQuery.data.by_status.accepted ?? 0)}
            hint="Queued for a later optimisation batch"
          />
          <SummaryTile
            label="Headroom estimate"
            value={`${formatCount(summaryQuery.data.incremental_clicks_estimate_total)} clicks`}
            hint="Conservative, not a forecast"
          />
          <SummaryTile
            label="Blocked by exclusions"
            value={formatCount(summaryQuery.data.excluded_queries)}
            hint="Markets or services not served"
            tone="caution"
          />
        </div>
      ) : null}

      <div className="mb-4 flex flex-wrap gap-1.5" role="tablist" aria-label="Opportunity views">
        {(
          [
            { value: "opportunities", label: "Opportunities" },
            { value: "keywords", label: "Keyword explorer" },
            { value: "excluded", label: "Excluded queries" },
          ] as const
        ).map((item) => (
          <button
            key={item.value}
            type="button"
            role="tab"
            aria-selected={tab === item.value}
            onClick={() => setTab(item.value)}
            className={
              tab === item.value
                ? "rounded-[5px] border border-accent bg-accent-soft px-2.5 py-1.5 text-xs font-medium text-accent-ink"
                : "rounded-[5px] border border-line px-2.5 py-1.5 text-xs text-ink-muted hover:bg-hover"
            }
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === "keywords" ? (
        <ClusterExplorer siteId={activeSite.id} />
      ) : tab === "excluded" ? (
        <Panel>
          <PanelHeader
            title="Excluded queries"
            description="Queries blocked by a verified business exclusion, with the exact term that matched. Nothing here is silently dropped."
          />
          {excludedQuery.isLoading ? (
            <TableSkeleton rows={8} columns={4} />
          ) : (excludedQuery.data?.items ?? []).length === 0 ? (
            <EmptyState
              title="No queries have been excluded"
              description="Add excluded locations or services to the business profile, then run detection. For example a UK accommodation business that does not operate in London."
            />
          ) : (
            <DataTable
              caption="Excluded queries"
              rows={excludedQuery.data?.items ?? []}
              rowKey={(row) => row.id}
              columns={[
                { key: "query", header: "Query", render: (row) => <Cell>{row.query}</Cell> },
                {
                  key: "impressions",
                  header: "Impressions",
                  align: "right",
                  render: (row) => formatCount(row.impressions),
                },
                {
                  key: "clicks",
                  header: "Clicks",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => formatCount(row.clicks),
                },
                {
                  key: "reason",
                  header: "Blocked because",
                  render: (row) => (
                    <span className="flex flex-wrap gap-1">
                      {row.reasons.map((reason) => (
                        <Badge key={reason} tone="negative">
                          {humanise(reason)}
                        </Badge>
                      ))}
                      {row.matched_terms.map((term) => (
                        <Badge key={term} tone="neutral">
                          {term}
                        </Badge>
                      ))}
                    </span>
                  ),
                },
                {
                  key: "cluster",
                  header: "Cluster",
                  hideOnMobile: true,
                  render: (row) => <Cell muted>{row.cluster_label ?? NO_DATA}</Cell>,
                },
              ]}
            />
          )}
        </Panel>
      ) : (
        <Panel>
          <PanelHeader
            title="Review queue"
            description={data ? `${formatCount(data.meta.total)} items match the current filters` : undefined}
          />

          <div className="flex flex-wrap items-end gap-2 border-b border-line px-4 py-3">
            <div>
              <label className="sr-only" htmlFor="status-filter">
                Status
              </label>
              <Select
                id="status-filter"
                value={status}
                onChange={(event) => {
                  setStatus(event.target.value);
                  setOffset(0);
                  setSelected(new Set());
                }}
              >
                {STATUS_TABS.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="sr-only" htmlFor="type-filter">
                Type
              </label>
              <Select
                id="type-filter"
                value={typeFilter}
                onChange={(event) => {
                  setTypeFilter(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="">Any type</option>
                {TYPES.map((type) => (
                  <option key={type} value={type}>
                    {opportunityTypeLabel(type)}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="sr-only" htmlFor="kind-filter">
                Kind
              </label>
              <Select
                id="kind-filter"
                value={kindFilter}
                onChange={(event) => {
                  setKindFilter(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="">Scored and technical</option>
                <option value="opportunity">Scored opportunities</option>
                <option value="diagnosis">Technical findings</option>
              </Select>
            </div>
            <div className="w-28">
              <label className="sr-only" htmlFor="min-score">
                Minimum score
              </label>
              <Input
                id="min-score"
                type="number"
                min={0}
                max={100}
                value={minScore}
                onChange={(event) => {
                  setMinScore(event.target.value);
                  setOffset(0);
                }}
                placeholder="Min score"
              />
            </div>
            <div className="min-w-40 flex-1">
              <label className="sr-only" htmlFor="opp-search">
                Search
              </label>
              <Input
                id="opp-search"
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search title, cluster or page"
              />
            </div>
            <Button
              size="sm"
              variant={reviewOnly ? "primary" : "secondary"}
              onClick={() => {
                setReviewOnly((value) => !value);
                setOffset(0);
              }}
              aria-pressed={reviewOnly}
            >
              Needs review
            </Button>
          </div>

          {selectedIds.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2 border-b border-line bg-accent-soft/40 px-4 py-2.5">
              <span className="text-xs font-medium text-ink">{selectedIds.length} selected</span>
              <Input
                value={bulkNote}
                onChange={(event) => setBulkNote(event.target.value)}
                placeholder="Optional note for the audit trail"
                className="max-w-xs"
              />
              <Button size="sm" onClick={() => bulkUpdate("reviewing")} disabled={!can("editor")}>
                Mark reviewing
              </Button>
              <Button size="sm" onClick={() => bulkUpdate("accepted")} disabled={!can("editor")}>
                Accept
              </Button>
              <Button size="sm" onClick={() => bulkUpdate("deferred")} disabled={!can("editor")}>
                Defer
              </Button>
              <Button
                size="sm"
                variant="danger"
                onClick={() => bulkUpdate("dismissed")}
                disabled={!can("editor")}
              >
                Dismiss
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
                Clear
              </Button>
            </div>
          ) : null}

          {error ? (
            <ErrorState error={error} onRetry={() => mutate()} />
          ) : isLoading && !data ? (
            <TableSkeleton rows={10} columns={8} />
          ) : (
            <>
              <DataTable
                caption="Opportunity review queue"
                rows={data?.items ?? []}
                rowKey={(row) => row.id}
                sort={sort}
                onSortChange={(next) => {
                  setSort(next);
                  setOffset(0);
                }}
                onRowClick={(row) => setOpenId(row.id)}
                selectedKeys={selected}
                onToggleRow={(id) =>
                  setSelected((current) => {
                    const next = new Set(current);
                    if (next.has(id)) next.delete(id);
                    else next.add(id);
                    return next;
                  })
                }
                onToggleAll={(checked) =>
                  setSelected(checked ? new Set((data?.items ?? []).map((row) => row.id)) : new Set())
                }
                emptyState={
                  <EmptyState
                    title="Nothing to review here"
                    description={
                      (summaryQuery.data?.by_status
                        ? Object.keys(summaryQuery.data.by_status).length === 0
                        : true)
                        ? "Run detection once a crawl and some search data are in place. Opportunities only appear where there is real evidence behind them."
                        : "No items match these filters. Try widening the status or clearing the search."
                    }
                    action={
                      <Button variant="primary" size="sm" onClick={runDetection} disabled={!can("editor")}>
                        Run detection
                      </Button>
                    }
                  />
                }
                columns={[
                  {
                    key: "score",
                    header: "Score",
                    sortKey: "score",
                    align: "right",
                    width: "72px",
                    render: (row) =>
                      row.score_display === null ? (
                        <Cell muted title="Technical findings carry no data-driven score by design">
                          n/a
                        </Cell>
                      ) : (
                        <span className="flex items-center justify-end gap-1">
                          <span className="font-semibold text-ink">{formatScore(row.score_display)}</span>
                          {row.is_provisional ? (
                            <Badge tone="caution" title="Partial data coverage; treat as provisional">
                              prov
                            </Badge>
                          ) : null}
                        </span>
                      ),
                  },
                  {
                    key: "type",
                    header: "Type",
                    render: (row) => (
                      <Badge tone={row.kind === "diagnosis" ? "neutral" : "accent"}>
                        {opportunityTypeLabel(row.type)}
                      </Badge>
                    ),
                  },
                  {
                    key: "title",
                    header: "Opportunity",
                    render: (row) => (
                      <div className="min-w-0">
                        <span className="block truncate text-ink">{row.title}</span>
                        <span className="block truncate text-2xs text-ink-subtle">
                          {row.page_url ? pathOf(row.page_url) : NO_DATA}
                        </span>
                      </div>
                    ),
                  },
                  {
                    key: "impressions",
                    header: "Impr.",
                    sortKey: "impressions",
                    align: "right",
                    hideOnMobile: true,
                    render: (row) => formatCount(row.impressions),
                  },
                  {
                    key: "ctr",
                    header: "CTR",
                    sortKey: "ctr",
                    align: "right",
                    hideOnMobile: true,
                    render: (row) => (
                      <span className="flex flex-col items-end">
                        <span>{formatRate(row.ctr)}</span>
                        {row.baseline_ctr !== null ? (
                          <span className="text-2xs text-ink-subtle">
                            base {formatRate(row.baseline_ctr)}
                          </span>
                        ) : null}
                      </span>
                    ),
                  },
                  {
                    key: "position",
                    header: "Pos.",
                    sortKey: "avg_position",
                    align: "right",
                    hideOnMobile: true,
                    render: (row) => formatPosition(row.avg_position),
                  },
                  {
                    key: "estimate",
                    header: "Headroom",
                    sortKey: "incremental_clicks_estimate",
                    align: "right",
                    hideOnMobile: true,
                    render: (row) => (
                      <Cell
                        muted
                        title="impressions × max(0, baseline CTR − actual CTR). An estimate, not a forecast."
                      >
                        {row.incremental_clicks_estimate === null
                          ? NO_DATA
                          : `${formatCount(Math.round(row.incremental_clicks_estimate))}`}
                      </Cell>
                    ),
                  },
                  {
                    key: "confidence",
                    header: "Confidence",
                    hideOnMobile: true,
                    render: (row) => (
                      <Badge
                        tone={
                          row.confidence === "high"
                            ? "positive"
                            : row.confidence === "medium"
                              ? "accent"
                              : row.requires_review
                                ? "caution"
                                : "neutral"
                        }
                      >
                        {humanise(row.confidence)}
                      </Badge>
                    ),
                  },
                  {
                    key: "status",
                    header: "Status",
                    align: "right",
                    render: (row) => (
                      <Badge
                        tone={
                          row.status === "accepted"
                            ? "positive"
                            : row.status === "dismissed"
                              ? "neutral"
                              : row.status === "reviewing"
                                ? "accent"
                                : row.status === "deferred"
                                  ? "caution"
                                  : "neutral"
                        }
                      >
                        {humanise(row.status)}
                      </Badge>
                    ),
                  },
                ]}
              />
              {data ? (
                <Pagination
                  total={data.meta.total}
                  limit={data.meta.limit}
                  offset={data.meta.offset}
                  onOffsetChange={(next) => {
                    setOffset(next);
                    setSelected(new Set());
                  }}
                  label="items"
                />
              ) : null}
            </>
          )}
        </Panel>
      )}

      {tab === "opportunities" && runsQuery.data && runsQuery.data.length > 0 ? (
        <Panel className="mt-4">
          <PanelHeader title="Detection runs" description="Each run records its window, rules and coverage" />
          <DataTable
            caption="Detection runs"
            rows={runsQuery.data}
            rowKey={(run) => run.id}
            columns={[
              {
                key: "started",
                header: "Started",
                render: (run) => <Cell muted>{formatRelativeTime(run.started_at)}</Cell>,
              },
              {
                key: "status",
                header: "Status",
                render: (run) => (
                  <Badge tone={run.status === "succeeded" ? "positive" : "caution"}>
                    {humanise(run.status)}
                  </Badge>
                ),
              },
              {
                key: "window",
                header: "Window",
                hideOnMobile: true,
                render: (run) => (
                  <Cell muted>
                    {formatDate(run.current_window_start)} – {formatDate(run.current_window_end)}
                  </Cell>
                ),
              },
              {
                key: "clusters",
                header: "Clusters",
                align: "right",
                render: (run) => formatCount(run.clusters_built),
              },
              {
                key: "created",
                header: "New",
                align: "right",
                render: (run) => formatCount(run.opportunities_created),
              },
              {
                key: "updated",
                header: "Updated",
                align: "right",
                hideOnMobile: true,
                render: (run) => formatCount(run.opportunities_updated),
              },
              {
                key: "excluded",
                header: "Excluded clusters",
                align: "right",
                hideOnMobile: true,
                render: (run) => formatCount(run.excluded_count),
              },
              {
                key: "rules",
                header: "Rules",
                align: "right",
                hideOnMobile: true,
                render: (run) => <Cell mono muted>{run.rule_version}</Cell>,
              },
            ]}
          />
        </Panel>
      ) : null}

      <OpportunityDrawer
        siteId={activeSite.id}
        opportunityId={openId}
        canEdit={can("editor")}
        onClose={() => setOpenId(null)}
        onUpdated={async () => {
          await Promise.all([mutate(), summaryQuery.mutate()]);
        }}
      />
    </>
  );
}

function SummaryTile({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: "neutral" | "caution";
}) {
  return (
    <Panel className="p-3.5">
      <p className="text-2xs tracking-wide text-ink-subtle uppercase">{label}</p>
      <p className={tone === "caution" ? "mt-1 text-lg font-semibold text-caution" : "mt-1 text-lg font-semibold text-ink"}>
        {value}
      </p>
      {hint ? <p className="mt-0.5 text-2xs text-ink-subtle">{hint}</p> : null}
    </Panel>
  );
}

export function TrendCell({ value }: { value: number | null }) {
  return <span className="text-xs text-ink-muted">{formatRelativeChange(value)}</span>;
}
