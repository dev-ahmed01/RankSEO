"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Divider, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination, type SortState } from "@/components/ui/table";
import { buildQuery, fetcher, waitForJob } from "@/lib/api";
import {
  formatCount,
  formatRelativeTime,
  formatScore,
  humanise,
  NO_DATA,
  pathOf,
  recommendationStatusTone,
} from "@/lib/format";
import type {
  BusinessProfile,
  OptimisationRecommendation,
  OptimisationSummary,
  Paginated,
} from "@/lib/types";
import { BulkGenerateDialog } from "./bulk-generate-dialog";
import { RecommendationDrawer } from "./recommendation-drawer";

const LIMIT = 50;

const STATUS_TABS: { value: string; label: string }[] = [
  { value: "under_review,approved,scheduled,measuring", label: "Active" },
  { value: "under_review", label: "Needs review" },
  { value: "approved,scheduled", label: "Approved / scheduled" },
  { value: "published,measuring,retained", label: "Published" },
  { value: "rejected", label: "Rejected" },
  { value: "failed,cancelled,superseded", label: "Closed out" },
  { value: "", label: "All" },
];

type Tab = "overview" | "recommendations" | "rules";

export default function OptimisationPage() {
  const { activeSite, can, toast } = useApp();
  const [tab, setTab] = useState<Tab>("overview");
  const [status, setStatus] = useState("under_review,approved,scheduled,measuring");
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState<SortState>({ sort: "updated_at", order: "desc" });
  const [openId, setOpenId] = useState<string | null>(null);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [genError, setGenError] = useState<unknown>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebounced(search);
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const summaryKey = activeSite ? `/sites/${activeSite.id}/optimisation/summary` : null;
  const summaryQuery = useSWR<OptimisationSummary>(summaryKey, fetcher, { revalidateOnFocus: false });

  const query = buildQuery({
    limit: LIMIT, offset, sort: sort.sort, order: sort.order, status: status || undefined,
  });
  const recsKey = activeSite ? `/sites/${activeSite.id}/optimisation/recommendations${query}` : null;
  const { data, error, isLoading, mutate } = useSWR<Paginated<OptimisationRecommendation>>(recsKey, fetcher, {
    revalidateOnFocus: false, keepPreviousData: true,
  });

  const businessProfileKey = activeSite ? `/sites/${activeSite.id}/business-profile` : null;
  const businessProfileQuery = useSWR<BusinessProfile | null>(businessProfileKey, (p: string) => fetcher<BusinessProfile | null>(p));

  const filteredRows = (data?.items ?? []).filter((row) => {
    if (!debounced) return true;
    const needle = debounced.toLowerCase();
    return (
      row.reason.toLowerCase().includes(needle) ||
      (row.page_url ?? "").toLowerCase().includes(needle)
    );
  });

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Optimisation" />
        <Panel>
          <EmptyState title="Select a website" description="Choose a website from the switcher." />
        </Panel>
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Optimisation"
        description="Deterministic metadata candidates generated from your accepted opportunities and verified business facts. No AI API is required for any of this. Nothing here is published to your website — see Integrations for the (Batch 2 Phase 5) publishing connector."
        actions={
          <Button variant="primary" onClick={() => setBulkOpen(true)} disabled={!can("editor")}>
            Bulk generate
          </Button>
        }
      />

      {genError ? (
        <div className="mb-4">
          <InlineError error={genError} />
        </div>
      ) : null}

      {summaryQuery.data ? (
        <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
          <SummaryTile label="Needs review" value={formatCount(summaryQuery.data.needs_review)} />
          <SummaryTile
            label="Approved / scheduled"
            value={formatCount(
              (summaryQuery.data.by_status.approved ?? 0) + (summaryQuery.data.by_status.scheduled ?? 0),
            )}
          />
          <SummaryTile
            label="Average quality score"
            value={summaryQuery.data.average_quality_score === null ? NO_DATA : formatScore(summaryQuery.data.average_quality_score)}
          />
          <SummaryTile label="Rejected" value={formatCount(summaryQuery.data.by_status.rejected ?? 0)} />
        </div>
      ) : null}

      <div className="mb-4 flex flex-wrap gap-1.5" role="tablist" aria-label="Optimisation views">
        {(
          [
            { value: "overview", label: "Overview" },
            { value: "recommendations", label: "Recommendations" },
            { value: "rules", label: "Business rules" },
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

      {tab === "overview" ? (
        <Panel>
          <PanelHeader
            title="Status breakdown"
            description="Every status a recommendation can be in, from Detected through to Retained or Rollback"
          />
          {summaryQuery.isLoading ? (
            <TableSkeleton rows={4} columns={2} />
          ) : (
            <dl className="divide-y divide-line">
              {[
                "detected", "candidate_generated", "validated", "under_review", "approved", "scheduled",
                "published", "measuring", "retained", "rollback", "rejected", "cancelled", "failed", "superseded",
              ].map((status_key) => (
                <div key={status_key} className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="flex items-center gap-2 text-xs text-ink-muted">
                    <Badge tone={recommendationStatusTone(status_key)}>{humanise(status_key)}</Badge>
                  </dt>
                  <dd className="text-sm text-ink">{formatCount(summaryQuery.data?.by_status[status_key] ?? 0)}</dd>
                </div>
              ))}
            </dl>
          )}
        </Panel>
      ) : tab === "rules" ? (
        <BusinessRulesPanel profile={businessProfileQuery.data ?? null} isLoading={businessProfileQuery.isLoading} />
      ) : (
        <Panel>
          <PanelHeader
            title="Metadata recommendations"
            description={data ? `${formatCount(data.meta.total)} matching the current filters` : undefined}
          />
          <div className="flex flex-wrap items-end gap-2 border-b border-line px-4 py-3">
            <div>
              <label className="sr-only" htmlFor="rec-status">
                Status
              </label>
              <Select
                id="rec-status" value={status}
                onChange={(event) => {
                  setStatus(event.target.value);
                  setOffset(0);
                }}
              >
                {STATUS_TABS.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </Select>
            </div>
            <div className="min-w-48 flex-1">
              <label className="sr-only" htmlFor="rec-search">
                Search
              </label>
              <Input
                id="rec-search" type="search" value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search reason or page URL"
              />
            </div>
          </div>

          {error ? (
            <ErrorState error={error} onRetry={() => mutate()} />
          ) : isLoading && !data ? (
            <TableSkeleton rows={10} columns={6} />
          ) : (
            <>
              <DataTable
                caption="Metadata recommendations"
                rows={filteredRows}
                rowKey={(row) => row.id}
                sort={sort}
                onSortChange={(next) => {
                  setSort(next);
                  setOffset(0);
                }}
                onRowClick={(row) => setOpenId(row.id)}
                emptyState={
                  <EmptyState
                    title="No recommendations yet"
                    description="Accept an opportunity in the Opportunities screen, then generate a recommendation for it here — or use Bulk generate to cover many pages at once."
                    action={
                      <Button variant="primary" size="sm" onClick={() => setBulkOpen(true)} disabled={!can("editor")}>
                        Bulk generate
                      </Button>
                    }
                  />
                }
                columns={[
                  {
                    key: "page",
                    header: "Page",
                    render: (row) => (
                      <div className="min-w-0">
                        <span className="block truncate font-mono text-xs text-ink" title={row.page_url ?? undefined}>
                          {pathOf(row.page_url)}
                        </span>
                        <span className="block truncate text-2xs text-ink-subtle">{row.reason}</span>
                      </div>
                    ),
                  },
                  {
                    key: "score",
                    header: "Score",
                    sortKey: "quality_score",
                    align: "right",
                    width: "64px",
                    render: (row) => (
                      <span className="font-semibold text-ink">{formatScore(row.quality_score)}</span>
                    ),
                  },
                  {
                    key: "status",
                    header: "Status",
                    sortKey: "status",
                    render: (row) => <Badge tone={recommendationStatusTone(row.status)}>{humanise(row.status)}</Badge>,
                  },
                  {
                    key: "risk",
                    header: "Risk",
                    hideOnMobile: true,
                    render: (row) => (
                      <Badge
                        tone={row.risk_assessment.level === "high" ? "negative" : row.risk_assessment.level === "medium" ? "caution" : "positive"}
                      >
                        {humanise(row.risk_assessment.level ?? "low")}
                      </Badge>
                    ),
                  },
                  {
                    key: "updated",
                    header: "Updated",
                    sortKey: "updated_at",
                    hideOnMobile: true,
                    render: (row) => <Cell muted>{formatRelativeTime(row.updated_at)}</Cell>,
                  },
                ]}
              />
              {data ? (
                <Pagination
                  total={data.meta.total} limit={data.meta.limit} offset={data.meta.offset}
                  onOffsetChange={setOffset} label="recommendations"
                />
              ) : null}
            </>
          )}
        </Panel>
      )}

      <RecommendationDrawer
        siteId={activeSite.id}
        recommendationId={openId}
        canEdit={can("editor")}
        onClose={() => setOpenId(null)}
        onUpdated={async () => {
          await Promise.all([mutate(), summaryQuery.mutate()]);
        }}
      />

      <BulkGenerateDialog
        open={bulkOpen}
        siteId={activeSite.id}
        onClose={() => setBulkOpen(false)}
        onStarted={async (jobId) => {
          setBulkOpen(false);
          try {
            const outcome = await waitForJob(jobId);
            if (outcome.status === "succeeded") {
              toast({
                tone: "success", title: "Bulk generation finished",
                description: `${outcome.result.created ?? 0} new recommendation(s) created`,
              });
            } else {
              toast({ tone: "error", title: `Bulk generation ${outcome.status}`, description: outcome.error ?? undefined });
            }
            await Promise.all([mutate(), summaryQuery.mutate()]);
          } catch (caught) {
            setGenError(caught);
          }
        }}
      />
    </>
  );
}

function SummaryTile({ label, value }: { label: string; value: string }) {
  return (
    <Panel className="p-3.5">
      <p className="text-2xs tracking-wide text-ink-subtle uppercase">{label}</p>
      <p className="mt-1 text-lg font-semibold text-ink">{value}</p>
    </Panel>
  );
}

function BusinessRulesPanel({ profile, isLoading }: { profile: BusinessProfile | null; isLoading: boolean }) {
  if (isLoading) {
    return (
      <Panel>
        <TableSkeleton rows={6} columns={2} />
      </Panel>
    );
  }
  if (!profile) {
    return (
      <Panel>
        <EmptyState
          title="No business profile yet"
          description="Set up the business profile on the Websites screen first — it is what the metadata engine checks every candidate against."
        />
      </Panel>
    );
  }
  return (
    <Panel>
      <PanelHeader
        title="Business rules the metadata engine enforces"
        description="Read-only here; edit on the Websites screen's business profile."
      />
      <div className="flex flex-col gap-4 p-4">
        <Notice tone="info">
          Every generated candidate is checked against these facts before it can be recommended.
          Excluded locations and services are absolute blocks, enforced outside the quality score.
        </Notice>
        <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <RuleBlock label="Served services" values={profile.served_services} tone="positive" />
          <RuleBlock label="Excluded services" values={profile.excluded_services} tone="negative" />
          <RuleBlock label="Served locations" values={[...profile.served_cities, ...profile.served_countries]} tone="positive" />
          <RuleBlock label="Excluded locations" values={profile.excluded_locations} tone="negative" />
          <RuleBlock label="Brand terms" values={profile.brand_terms} tone="neutral" />
          <RuleBlock label="Conversion goals" values={profile.conversion_goals} tone="neutral" />
        </dl>
        <Divider />
        <div>
          <p className="text-2xs tracking-wide text-ink-subtle uppercase">Brand constraints (free text)</p>
          <p className="mt-1 text-xs text-ink-muted">
            {profile.brand_constraints || "None set."}
          </p>
        </div>
      </div>
    </Panel>
  );
}

function RuleBlock({ label, values, tone }: { label: string; values: string[]; tone: "positive" | "negative" | "neutral" }) {
  return (
    <div>
      <p className="text-2xs tracking-wide text-ink-subtle uppercase">{label}</p>
      {values.length === 0 ? (
        <p className="mt-1 text-xs text-ink-subtle">None configured</p>
      ) : (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {values.map((value) => (
            <Badge key={value} tone={tone}>
              {value}
            </Badge>
          ))}
        </div>
      )}
    </div>
  );
}
