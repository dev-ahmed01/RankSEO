"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { DualTrend, TrendChart } from "@/components/charts";
import { ProvenanceBar, WindowSummary } from "@/components/provenance";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { buildQuery, fetcher } from "@/lib/api";
import {
  changeTone,
  formatCount,
  formatPointChange,
  formatPosition,
  formatRate,
  formatRelativeChange,
  NO_DATA,
  pathOf,
} from "@/lib/format";
import type { DimensionRow, SearchAnalytics } from "@/lib/types";
import { ImportPanel } from "./import-panel";

const DIMENSIONS = [
  { value: "date", label: "By date" },
  { value: "query", label: "By query" },
  { value: "page", label: "By page" },
  { value: "device", label: "By device" },
  { value: "country", label: "By country" },
] as const;

const WINDOWS = [7, 28, 90];
const LIMIT = 50;

type Dimension = (typeof DIMENSIONS)[number]["value"];

export default function SearchIntelligencePage() {
  const { activeSite } = useApp();
  const [dimension, setDimension] = useState<Dimension>("query");
  const [windowDays, setWindowDays] = useState(28);
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [offset, setOffset] = useState(0);
  const [metric, setMetric] = useState<"clicks" | "impressions" | "ctr" | "avg_position">("impressions");

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebounced(search);
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setOffset(0);
  }, [dimension, windowDays]);

  const query = buildQuery({
    dimension,
    window_days: windowDays,
    limit: LIMIT,
    offset,
    search: debounced || undefined,
    compare: true,
  });
  const key = activeSite ? `/sites/${activeSite.id}/search/analytics${query}` : null;
  const { data, error, isLoading, mutate } = useSWR<SearchAnalytics>(key, fetcher, {
    revalidateOnFocus: false,
    keepPreviousData: true,
  });

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Search Intelligence" />
        <Panel>
          <EmptyState title="Select a website" description="Choose a website from the switcher." />
        </Panel>
      </>
    );
  }

  const labelKey: Record<Dimension, string> = {
    date: "date",
    query: "query",
    page: "page",
    device: "device",
    country: "country",
  };

  return (
    <>
      <PageHeader
        title="Search Intelligence"
        description="Observed Search Console performance for this website. Impressions are what Google recorded for this property, not total market search volume."
        actions={
          <>
            <label className="sr-only" htmlFor="window">
              Period
            </label>
            <Select
              id="window"
              value={windowDays}
              onChange={(event) => setWindowDays(Number(event.target.value))}
            >
              {WINDOWS.map((option) => (
                <option key={option} value={option}>
                  Last {option} complete days
                </option>
              ))}
            </Select>
            <a
              href={`/api/v1/sites/${activeSite.id}/search/export?dimension=${
                dimension === "device" || dimension === "country" ? "query" : dimension
              }&window_days=${windowDays}`}
              download
            >
              <Button>Export CSV</Button>
            </a>
            <Button onClick={() => mutate()} disabled={isLoading}>
              Refresh
            </Button>
          </>
        }
      />

      {error ? (
        <Panel>
          <ErrorState error={error} onRetry={() => mutate()} />
        </Panel>
      ) : isLoading && !data ? (
        <TableSkeleton rows={10} columns={6} />
      ) : !data || data.timeseries.length === 0 ? (
        <div className="flex flex-col gap-4">
          <Panel>
            <EmptyState
              title="No search performance data yet"
              description="Connect Google Search Console for a daily sync, or import a Search Console CSV export below. RankSEO will not invent data to fill this screen."
            />
          </Panel>
          <ImportPanel siteId={activeSite.id} onImported={() => mutate()} />
        </div>
      ) : (
        <div className="flex flex-col gap-4">
          <ProvenanceBar provenance={data.provenance} windows={data.windows} />

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <TotalsTile
              label="Clicks"
              value={formatCount(data.totals.current.clicks)}
              change={formatRelativeChange(data.totals.clicks_change)}
              tone={changeTone(data.totals.clicks_change)}
            />
            <TotalsTile
              label="Impressions"
              value={formatCount(data.totals.current.impressions)}
              change={formatRelativeChange(data.totals.impressions_change)}
              tone={changeTone(data.totals.impressions_change)}
              note="Observed site impressions"
            />
            <TotalsTile
              label="CTR"
              value={formatRate(data.totals.current.ctr)}
              change={formatPointChange(data.totals.ctr_change_pp)}
              tone={changeTone(data.totals.ctr_change_pp)}
              note="sum(clicks) / sum(impressions)"
            />
            <TotalsTile
              label="Average position"
              value={formatPosition(data.totals.current.avg_position)}
              change={
                data.totals.position_change === null
                  ? NO_DATA
                  : `${data.totals.position_change > 0 ? "+" : ""}${data.totals.position_change.toFixed(1)}`
              }
              tone={changeTone(data.totals.position_change, { inverted: true })}
              note="Impression-weighted, lower is better"
            />
          </div>

          <Panel>
            <PanelHeader
              title="Trend"
              description={<WindowSummary windows={data.windows} />}
              actions={
                <>
                  <label className="sr-only" htmlFor="metric">
                    Metric
                  </label>
                  <Select
                    id="metric"
                    value={metric}
                    onChange={(event) => setMetric(event.target.value as typeof metric)}
                  >
                    <option value="impressions">Impressions</option>
                    <option value="clicks">Clicks</option>
                    <option value="ctr">CTR</option>
                    <option value="avg_position">Average position</option>
                  </Select>
                </>
              }
            />
            <div className="pt-2">
              <TrendChart
                points={data.timeseries}
                metric={metric}
                caption={`${data.provenance.grain} grain from ${data.provenance.source}. Hollow points are days Search Console has not finalised.`}
              />
            </div>
            <div className="border-t border-line">
              <DualTrend points={data.timeseries} caption="Impressions (pale) against clicks (solid), per day." />
            </div>
          </Panel>

          <Panel>
            <PanelHeader
              title="Breakdown"
              description={
                dimension === "query"
                  ? "Query rows come from the page+query grain, which omits queries Google anonymises."
                  : undefined
              }
              actions={
                <>
                  <label className="sr-only" htmlFor="dimension">
                    Dimension
                  </label>
                  <Select
                    id="dimension"
                    value={dimension}
                    onChange={(event) => setDimension(event.target.value as Dimension)}
                  >
                    {DIMENSIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </Select>
                </>
              }
            />
            {dimension !== "date" ? (
              <div className="border-b border-line px-4 py-3">
                <label className="sr-only" htmlFor="row-search">
                  Filter rows
                </label>
                <Input
                  id="row-search"
                  type="search"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder={`Filter by ${labelKey[dimension]}`}
                  className="max-w-sm"
                />
              </div>
            ) : null}

            <DataTable
              caption={`Search performance ${DIMENSIONS.find((d) => d.value === dimension)?.label}`}
              rows={data.rows}
              rowKey={(row) => String(row[labelKey[dimension]] ?? row.date ?? Math.random())}
              emptyState={
                <EmptyState
                  title="No rows for this breakdown"
                  description={
                    dimension === "query" || dimension === "device" || dimension === "country"
                      ? "This breakdown needs the page+query grain. A Search Console sync or a daily CSV export with page and query columns provides it."
                      : "No rows match the current filter."
                  }
                />
              }
              columns={[
                {
                  key: "label",
                  header: DIMENSIONS.find((d) => d.value === dimension)?.label.replace("By ", "") ?? "Row",
                  render: (row: DimensionRow) => {
                    const value = String(row[labelKey[dimension]] ?? "");
                    return dimension === "page" ? (
                      <Cell mono title={value}>
                        {pathOf(value)}
                      </Cell>
                    ) : (
                      <Cell title={value}>{value || NO_DATA}</Cell>
                    );
                  },
                },
                {
                  key: "clicks",
                  header: "Clicks",
                  align: "right",
                  render: (row) => formatCount(row.clicks),
                },
                {
                  key: "clicks_change",
                  header: "Δ clicks",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => (
                    <ChangeCell value={row.clicks_change} formatter={formatRelativeChange} />
                  ),
                },
                {
                  key: "impressions",
                  header: "Impressions",
                  align: "right",
                  render: (row) => formatCount(row.impressions),
                },
                {
                  key: "impressions_change",
                  header: "Δ impr.",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => (
                    <ChangeCell value={row.impressions_change} formatter={formatRelativeChange} />
                  ),
                },
                {
                  key: "ctr",
                  header: "CTR",
                  align: "right",
                  render: (row) => formatRate(row.ctr),
                },
                {
                  key: "ctr_change",
                  header: "Δ CTR",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => <ChangeCell value={row.ctr_change_pp} formatter={formatPointChange} />,
                },
                {
                  key: "position",
                  header: "Position",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => formatPosition(row.avg_position),
                },
              ]}
            />
            {dimension !== "date" ? (
              <Pagination
                total={data.meta.total}
                limit={data.meta.limit}
                offset={data.meta.offset}
                onOffsetChange={setOffset}
                label="rows"
              />
            ) : null}
          </Panel>

          <ImportPanel siteId={activeSite.id} onImported={() => mutate()} />
        </div>
      )}
    </>
  );
}

function TotalsTile({
  label,
  value,
  change,
  tone,
  note,
}: {
  label: string;
  value: string;
  change: string;
  tone: "positive" | "negative" | "neutral";
  note?: string;
}) {
  const toneClass = {
    positive: "text-positive",
    negative: "text-negative",
    neutral: "text-ink-subtle",
  }[tone];
  return (
    <Panel className="p-4">
      <p className="text-xs font-medium text-ink-muted">{label}</p>
      <p className="mt-1.5 text-2xl leading-none font-semibold text-ink">{value}</p>
      <p className={`mt-1.5 text-xs font-medium ${toneClass}`}>{change}</p>
      {note ? <p className="mt-1 text-2xs text-ink-subtle">{note}</p> : null}
    </Panel>
  );
}

function ChangeCell({
  value,
  formatter,
}: {
  value: number | null | undefined;
  formatter: (value: number | null | undefined) => string;
}) {
  const tone = changeTone(value);
  const toneClass = {
    positive: "text-positive",
    negative: "text-negative",
    neutral: "text-ink-subtle",
  }[tone];
  return <span className={toneClass}>{formatter(value)}</span>;
}

export function CoverageBadges({ sources }: { sources: { source: string; has_data: boolean }[] }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {sources.map((entry) => (
        <Badge key={entry.source} tone={entry.has_data ? "positive" : "neutral"}>
          {entry.source}
        </Badge>
      ))}
    </div>
  );
}

export function ImportNotice() {
  return (
    <Notice tone="info">
      Aggregate-period exports (Search Console&rsquo;s Queries.csv and Pages.csv) are stored as period
      totals. RankSEO will never expand them into fabricated daily rows.
    </Notice>
  );
}
