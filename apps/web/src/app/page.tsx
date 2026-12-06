"use client";

import Link from "next/link";
import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { DualTrend, TrendChart } from "@/components/charts";
import { MetricCard } from "@/components/metric-card";
import { DemoWorkspaceBanner, ProvenanceBar } from "@/components/provenance";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { CardsSkeleton, EmptyState, ErrorState, Skeleton, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { fetcher } from "@/lib/api";
import {
  formatCount,
  formatPosition,
  formatRate,
  formatRelativeTime,
  formatScore,
  pathOf,
  opportunityTypeLabel,
} from "@/lib/format";
import type { Overview } from "@/lib/types";

const WINDOW_OPTIONS = [7, 28, 90];

export default function OverviewPage() {
  const { activeSite, activeWorkspace, sites, loading } = useApp();
  const [windowDays, setWindowDays] = useState(28);
  const [metric, setMetric] = useState<"clicks" | "impressions" | "ctr" | "avg_position">("clicks");

  const key = activeSite ? `/sites/${activeSite.id}/overview?window_days=${windowDays}` : null;
  const { data, error, isLoading, mutate } = useSWR<Overview>(key, fetcher, {
    revalidateOnFocus: false,
  });

  if (loading) {
    return (
      <>
        <Skeleton className="h-7 w-48" />
        <div className="mt-6">
          <CardsSkeleton />
        </div>
      </>
    );
  }

  if (sites.length === 0) {
    return (
      <>
        <PageHeader
          title="Overview"
          description="Register a website to start building its organic growth picture."
        />
        <Panel>
          <EmptyState
            title="No websites yet"
            description="Add a website you are authorised to analyse, verify ownership, then crawl it and connect its Search Console data. A demo workspace with two synthetic businesses is also available through the seed command."
            action={
              <Button variant="primary" onClick={() => undefined} className="pointer-events-none opacity-0">
                placeholder
              </Button>
            }
          />
          <div className="flex justify-center pb-10">
            <Link href="/websites">
              <Button variant="primary">Add a website</Button>
            </Link>
          </div>
        </Panel>
      </>
    );
  }

  return (
    <>
      {activeWorkspace?.kind === "demo" ? (
        <DemoWorkspaceBanner workspaceName={activeWorkspace.name} />
      ) : null}

      <PageHeader
        title="Overview"
        description={
          activeSite
            ? `Organic search performance for ${activeSite.name}, compared against the previous equal-length period.`
            : undefined
        }
        meta={
          activeSite ? (
            <>
              <Badge tone={activeSite.is_verified ? "positive" : "caution"}>
                {activeSite.is_verified ? "Verified" : "Not verified"}
              </Badge>
              <span className="text-2xs text-ink-subtle">{activeSite.url_prefix}</span>
              {activeSite.last_crawl_at ? (
                <span className="text-2xs text-ink-subtle">
                  Last crawl {formatRelativeTime(activeSite.last_crawl_at)}
                </span>
              ) : (
                <span className="text-2xs text-caution">Never crawled</span>
              )}
            </>
          ) : undefined
        }
        actions={
          <>
            <label className="sr-only" htmlFor="window">
              Comparison period
            </label>
            <Select
              id="window"
              value={windowDays}
              onChange={(event) => setWindowDays(Number(event.target.value))}
            >
              {WINDOW_OPTIONS.map((option) => (
                <option key={option} value={option}>
                  Last {option} complete days
                </option>
              ))}
            </Select>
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
      ) : isLoading || !data ? (
        <CardsSkeleton />
      ) : (
        <div className="flex flex-col gap-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {data.cards.map((card) => (
              <MetricCard key={card.key} card={card} />
            ))}
          </div>

          <ProvenanceBar provenance={data.provenance} windows={data.windows} />

          <Panel>
            <PanelHeader
              title="Search performance"
              description={data.windows.note}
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
                    <option value="clicks">Clicks</option>
                    <option value="impressions">Impressions</option>
                    <option value="ctr">CTR</option>
                    <option value="avg_position">Average position</option>
                  </Select>
                </>
              }
            />
            {data.timeseries.length === 0 ? (
              <EmptyState
                title="No search data for this period"
                description="Connect Google Search Console or import a CSV export, then this chart will fill in. It stays empty rather than showing a placeholder."
                action={
                  <Link href="/integrations">
                    <Button variant="primary" size="sm">
                      Set up a data source
                    </Button>
                  </Link>
                }
              />
            ) : (
              <>
                <div className="pt-2">
                  <TrendChart
                    points={data.timeseries}
                    metric={metric}
                    highlightFrom={data.windows.current_start}
                    caption={`${data.provenance.source === "fixture" ? "Synthetic demo data" : "Search Console data"}, ${
                      data.provenance.grain
                    } grain. Hollow points are days Search Console has not finalised.`}
                  />
                </div>
                <div className="border-t border-line">
                  <DualTrend
                    points={data.timeseries}
                    caption="Impressions (pale) against clicks (solid), per day."
                  />
                </div>
              </>
            )}
          </Panel>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Panel>
              <PanelHeader
                title="Top pages"
                description="By clicks in the current window"
                actions={
                  <Link href="/search?dimension=page">
                    <Button size="sm">View all</Button>
                  </Link>
                }
              />
              {data.top_pages.length === 0 ? (
                <EmptyState title="No page data yet" description="Page rows appear once search data is ingested." />
              ) : (
                <DataTable
                  caption="Top pages by clicks"
                  rows={data.top_pages}
                  rowKey={(row) => row.page_url}
                  columns={[
                    {
                      key: "page",
                      header: "Page",
                      render: (row) => (
                        <Cell title={row.page_url} mono>
                          {pathOf(row.page_url)}
                        </Cell>
                      ),
                    },
                    {
                      key: "clicks",
                      header: "Clicks",
                      align: "right",
                      render: (row) => formatCount(row.clicks),
                    },
                    {
                      key: "impressions",
                      header: "Impr.",
                      align: "right",
                      hideOnMobile: true,
                      render: (row) => formatCount(row.impressions),
                    },
                    {
                      key: "ctr",
                      header: "CTR",
                      align: "right",
                      render: (row) => formatRate(row.ctr),
                    },
                    {
                      key: "position",
                      header: "Pos.",
                      align: "right",
                      hideOnMobile: true,
                      render: (row) => formatPosition(row.avg_position),
                    },
                  ]}
                />
              )}
            </Panel>

            <Panel>
              <PanelHeader
                title="Top queries"
                description="By observed impressions in the current window"
                actions={
                  <Link href="/search?dimension=query">
                    <Button size="sm">View all</Button>
                  </Link>
                }
              />
              {data.top_queries.length === 0 ? (
                <EmptyState
                  title="No query data yet"
                  description="Query rows require the page+query grain, which comes from a Search Console sync or a daily CSV export."
                />
              ) : (
                <DataTable
                  caption="Top queries by impressions"
                  rows={data.top_queries}
                  rowKey={(row) => row.query}
                  columns={[
                    { key: "query", header: "Query", render: (row) => <Cell>{row.query}</Cell> },
                    {
                      key: "impressions",
                      header: "Impr.",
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
                    { key: "ctr", header: "CTR", align: "right", render: (row) => formatRate(row.ctr) },
                    {
                      key: "position",
                      header: "Pos.",
                      align: "right",
                      hideOnMobile: true,
                      render: (row) => formatPosition(row.avg_position),
                    },
                  ]}
                />
              )}
            </Panel>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <Panel className="lg:col-span-2">
              <PanelHeader
                title="Highest-scoring opportunities"
                description="Scored from your own evidence, with hard business exclusions applied outside the score"
                actions={
                  <Link href="/opportunities">
                    <Button size="sm">Open Opportunities</Button>
                  </Link>
                }
              />
              {data.opportunity_summary.top.length === 0 ? (
                <EmptyState
                  title="No scored opportunities yet"
                  description="Run opportunity detection once a crawl and some search data are in place."
                  action={
                    <Link href="/opportunities">
                      <Button variant="primary" size="sm">
                        Go to Opportunities
                      </Button>
                    </Link>
                  }
                />
              ) : (
                <DataTable
                  caption="Highest-scoring opportunities"
                  rows={data.opportunity_summary.top}
                  rowKey={(row) => row.id}
                  columns={[
                    {
                      key: "score",
                      header: "Score",
                      align: "right",
                      width: "64px",
                      render: (row) => (
                        <span className="font-semibold text-ink">{formatScore(row.score)}</span>
                      ),
                    },
                    {
                      key: "type",
                      header: "Type",
                      render: (row) => <Badge tone="accent">{opportunityTypeLabel(row.type)}</Badge>,
                    },
                    {
                      key: "title",
                      header: "Opportunity",
                      render: (row) => (
                        <Link
                          href={`/opportunities?open=${row.id}`}
                          className="text-accent hover:underline"
                        >
                          {row.title}
                        </Link>
                      ),
                    },
                    {
                      key: "impressions",
                      header: "Impr.",
                      align: "right",
                      hideOnMobile: true,
                      render: (row) => formatCount(row.impressions),
                    },
                    {
                      key: "ctr",
                      header: "CTR",
                      align: "right",
                      hideOnMobile: true,
                      render: (row) => formatRate(row.ctr),
                    },
                  ]}
                />
              )}
            </Panel>

            <Panel>
              <PanelHeader title="Crawl and review status" />
              <dl className="divide-y divide-line">
                <div className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="text-xs text-ink-muted">Pages in inventory</dt>
                  <dd className="text-sm font-medium text-ink">
                    {formatCount(data.crawl_summary.pages_active)}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="text-xs text-ink-muted">Last crawl</dt>
                  <dd className="text-sm text-ink">
                    {data.crawl_summary.last_crawl_finished_at
                      ? formatRelativeTime(data.crawl_summary.last_crawl_finished_at)
                      : "Never"}
                  </dd>
                </div>
                {Object.entries(data.opportunity_summary.by_status).map(([status, count]) => (
                  <div key={status} className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                    <dt className="text-xs text-ink-muted capitalize">{status}</dt>
                    <dd className="text-sm text-ink">{formatCount(count)}</dd>
                  </div>
                ))}
                <div className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="text-xs text-ink-muted">
                    Queries blocked by exclusions
                    <span className="mt-0.5 block text-2xs text-ink-subtle">
                      Markets or services the business does not serve
                    </span>
                  </dt>
                  <dd className="text-sm text-ink">
                    {formatCount(data.opportunity_summary.excluded_queries)}
                  </dd>
                </div>
              </dl>
              <div className="border-t border-line px-4 py-3">
                <Link href="/opportunities?tab=excluded" className="text-xs text-accent hover:underline">
                  View the excluded-query report
                </Link>
              </div>
            </Panel>
          </div>
        </div>
      )}

      {isLoading && data ? <TableSkeleton rows={2} columns={4} /> : null}
    </>
  );
}
