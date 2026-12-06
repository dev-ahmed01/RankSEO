"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { ProvenanceBar } from "@/components/provenance";
import { Drawer } from "@/components/ui/overlay";
import { Badge, Button, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination, type SortState } from "@/components/ui/table";
import { buildQuery, fetcher } from "@/lib/api";
import {
  formatCount,
  formatDate,
  formatPosition,
  formatRate,
  humanise,
  pathOf,
} from "@/lib/format";
import type { Cluster, ClusterDetail, Paginated } from "@/lib/types";

const INTENTS = ["transactional", "commercial", "local", "informational", "navigational", "unknown"];
const LIMIT = 50;

/**
 * Keyword explorer: deterministic lexical clusters built from the site's own
 * query data. Intent and geography filters are offered only because the backend
 * actually computes them.
 */
export function ClusterExplorer({ siteId }: { siteId: string }) {
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [intent, setIntent] = useState("");
  const [branded, setBranded] = useState("");
  const [geo, setGeo] = useState("");
  const [includeExcluded, setIncludeExcluded] = useState(false);
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState<SortState>({ sort: "impressions", order: "desc" });
  const [openId, setOpenId] = useState<string | null>(null);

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
    search: debounced || undefined,
    intent: intent || undefined,
    branded: branded || undefined,
    geo: geo || undefined,
    include_excluded: includeExcluded ? true : undefined,
  });

  const { data, error, isLoading, mutate } = useSWR<Paginated<Cluster>>(
    `/sites/${siteId}/clusters${query}`,
    fetcher,
    { revalidateOnFocus: false, keepPreviousData: true },
  );

  return (
    <>
      <Panel>
        <PanelHeader
          title="Keyword explorer"
          description="Query clusters built by deterministic lexical rules. No embeddings, no paid keyword API: every grouping is reproducible from your stored data."
        />
        <div className="flex flex-wrap items-end gap-2 border-b border-line px-4 py-3">
          <div className="min-w-40 flex-1">
            <label className="sr-only" htmlFor="cluster-search">
              Search clusters
            </label>
            <Input
              id="cluster-search"
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search cluster label"
            />
          </div>
          <div>
            <label className="sr-only" htmlFor="intent-filter">
              Intent
            </label>
            <Select
              id="intent-filter"
              value={intent}
              onChange={(event) => {
                setIntent(event.target.value);
                setOffset(0);
              }}
            >
              <option value="">Any intent</option>
              {INTENTS.map((value) => (
                <option key={value} value={value}>
                  {humanise(value)}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <label className="sr-only" htmlFor="branded-filter">
              Branded
            </label>
            <Select
              id="branded-filter"
              value={branded}
              onChange={(event) => {
                setBranded(event.target.value);
                setOffset(0);
              }}
            >
              <option value="">Branded and non-branded</option>
              <option value="true">Branded only</option>
              <option value="false">Non-branded only</option>
            </Select>
          </div>
          <div className="w-36">
            <label className="sr-only" htmlFor="geo-filter">
              Geography
            </label>
            <Input
              id="geo-filter"
              value={geo}
              onChange={(event) => {
                setGeo(event.target.value);
                setOffset(0);
              }}
              placeholder="Geo term"
            />
          </div>
          <Button
            size="sm"
            variant={includeExcluded ? "primary" : "secondary"}
            aria-pressed={includeExcluded}
            onClick={() => {
              setIncludeExcluded((value) => !value);
              setOffset(0);
            }}
          >
            Show excluded
          </Button>
        </div>

        {error ? (
          <ErrorState error={error} onRetry={() => mutate()} />
        ) : isLoading && !data ? (
          <TableSkeleton rows={10} columns={7} />
        ) : (
          <>
            <DataTable
              caption="Query clusters"
              rows={data?.items ?? []}
              rowKey={(row) => row.id}
              sort={sort}
              onSortChange={(next) => {
                setSort(next);
                setOffset(0);
              }}
              onRowClick={(row) => setOpenId(row.id)}
              emptyState={
                <EmptyState
                  title="No clusters yet"
                  description="Clusters are built during an opportunity run, from the page+query search data held for this website."
                />
              }
              columns={[
                {
                  key: "label",
                  header: "Cluster",
                  sortKey: "label",
                  render: (row) => (
                    <div className="min-w-0">
                      <span className="block truncate text-ink">{row.label}</span>
                      <span className="block truncate text-2xs text-ink-subtle">
                        {row.query_count} quer{row.query_count === 1 ? "y" : "ies"}
                        {row.head_terms.length > 0 ? ` · ${row.head_terms.slice(0, 4).join(", ")}` : ""}
                      </span>
                    </div>
                  ),
                },
                {
                  key: "intent",
                  header: "Intent",
                  render: (row) => (
                    <span className="flex flex-wrap items-center gap-1">
                      <Badge
                        tone={
                          row.intent === "transactional"
                            ? "positive"
                            : row.intent === "commercial"
                              ? "accent"
                              : row.intent === "local"
                                ? "accent"
                                : "neutral"
                        }
                        title={`Confidence ${(row.intent_confidence * 100).toFixed(0)}%`}
                      >
                        {humanise(row.intent)}
                      </Badge>
                      {row.is_branded ? <Badge tone="neutral">Brand</Badge> : null}
                    </span>
                  ),
                },
                {
                  key: "impressions",
                  header: "Impressions",
                  sortKey: "impressions",
                  align: "right",
                  render: (row) => formatCount(row.impressions),
                },
                {
                  key: "clicks",
                  header: "Clicks",
                  sortKey: "clicks",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => formatCount(row.clicks),
                },
                {
                  key: "ctr",
                  header: "CTR",
                  sortKey: "ctr",
                  align: "right",
                  render: (row) => formatRate(row.ctr),
                },
                {
                  key: "position",
                  header: "Position",
                  sortKey: "avg_position",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => formatPosition(row.avg_position),
                },
                {
                  key: "status",
                  header: "Eligibility",
                  align: "right",
                  render: (row) =>
                    row.is_excluded ? (
                      <Badge tone="negative" title={row.exclusion_reasons.map(humanise).join(", ")}>
                        Excluded
                      </Badge>
                    ) : (
                      <Badge tone="positive">Eligible</Badge>
                    ),
                },
              ]}
            />
            {data ? (
              <Pagination
                total={data.meta.total}
                limit={data.meta.limit}
                offset={data.meta.offset}
                onOffsetChange={setOffset}
                label="clusters"
              />
            ) : null}
          </>
        )}
      </Panel>

      <ClusterDrawer siteId={siteId} clusterId={openId} onClose={() => setOpenId(null)} />
    </>
  );
}

function ClusterDrawer({
  siteId,
  clusterId,
  onClose,
}: {
  siteId: string;
  clusterId: string | null;
  onClose: () => void;
}) {
  const key = clusterId ? `/sites/${siteId}/clusters/${clusterId}` : null;
  const { data, error, isLoading } = useSWR<ClusterDetail>(key, fetcher, { revalidateOnFocus: false });

  return (
    <Drawer
      open={Boolean(clusterId)}
      onClose={onClose}
      title={data?.cluster.label ?? "Cluster"}
      subtitle={
        data ? (
          <span className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral">{humanise(data.cluster.intent)}</Badge>
            <span className="text-2xs text-ink-subtle">
              {data.cluster.query_count} queries · rules {data.cluster.rule_version}
            </span>
          </span>
        ) : undefined
      }
      width="max-w-2xl"
    >
      {error ? (
        <ErrorState error={error} />
      ) : isLoading || !data ? (
        <TableSkeleton rows={8} columns={3} />
      ) : (
        <div className="flex flex-col gap-4 p-4">
          <ProvenanceBar provenance={data.provenance} />

          {data.cluster.is_excluded ? (
            <div className="rounded-[5px] border border-negative/30 bg-negative-soft px-3 py-2 text-xs text-negative">
              <p className="font-medium">Excluded from recommendations</p>
              <p className="mt-0.5">
                {data.cluster.exclusion_reasons.map(humanise).join(", ")}. The business does not serve
                this, so no optimisation is proposed regardless of observed demand.
              </p>
            </div>
          ) : null}

          <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-[5px] border border-line bg-line sm:grid-cols-4">
            {[
              ["Impressions", formatCount(data.cluster.impressions)],
              ["Clicks", formatCount(data.cluster.clicks)],
              ["CTR", formatRate(data.cluster.ctr)],
              ["Position", formatPosition(data.cluster.avg_position)],
            ].map(([label, value]) => (
              <div key={label} className="bg-surface px-3 py-2.5">
                <dt className="text-2xs text-ink-subtle">{label}</dt>
                <dd className="mt-0.5 text-sm font-medium text-ink">{value}</dd>
              </div>
            ))}
          </dl>

          {data.cluster.window_start ? (
            <p className="text-2xs text-ink-subtle">
              Window {formatDate(data.cluster.window_start)} – {formatDate(data.cluster.window_end)}.
              Impressions are this site&rsquo;s observed Search Console impressions, not total search
              volume.
            </p>
          ) : null}

          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Queries in this cluster
            </h3>
            <DataTable
              caption="Queries in this cluster"
              rows={data.members}
              rowKey={(row) => row.id}
              columns={[
                { key: "query", header: "Query", render: (row) => <Cell>{row.query}</Cell> },
                {
                  key: "similarity",
                  header: "Similarity",
                  align: "right",
                  render: (row) => (
                    <Cell muted title="Lexical similarity to the cluster seed">
                      {row.similarity.toFixed(2)}
                    </Cell>
                  ),
                },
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
                {
                  key: "assignment",
                  header: "Assigned",
                  align: "right",
                  hideOnMobile: true,
                  render: (row) => <Badge tone="neutral">{humanise(row.assignment)}</Badge>,
                },
              ]}
            />
          </section>

          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Pages receiving impressions
            </h3>
            {data.pages.length === 0 ? (
              <p className="text-xs text-ink-muted">No page attribution in this window.</p>
            ) : (
              <DataTable
                caption="Pages receiving impressions for this cluster"
                rows={data.pages}
                rowKey={(row) => row.page_url}
                columns={[
                  {
                    key: "page",
                    header: "Page",
                    render: (row) => (
                      <Cell mono title={row.page_url}>
                        {pathOf(row.page_url)}
                      </Cell>
                    ),
                  },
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
            {data.pages.length > 1 ? (
              <p className="mt-2 text-2xs text-ink-subtle">
                Several URLs appear for this cluster. That can be legitimate: Google may show different
                pages for different queries inside one cluster. RankSEO flags it for review rather than
                calling it a fault.
              </p>
            ) : null}
          </section>

          {data.cluster.geo_terms.length > 0 || data.cluster.service_terms.length > 0 ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Matched business terms
              </h3>
              <div className="flex flex-wrap gap-1.5">
                {data.cluster.geo_terms.map((term) => (
                  <Badge key={term} tone="accent">
                    geo: {term}
                  </Badge>
                ))}
                {data.cluster.service_terms.map((term) => (
                  <Badge key={term} tone="accent">
                    service: {term}
                  </Badge>
                ))}
              </div>
            </section>
          ) : (
            <p className="text-2xs text-ink-subtle">
              No verified business term matched this cluster&rsquo;s label, so its relevance rests on
              observed page performance and page content instead.
            </p>
          )}
        </div>
      )}
    </Drawer>
  );
}
