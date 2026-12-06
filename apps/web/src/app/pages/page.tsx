"use client";

import { useEffect, useMemo, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { ProvenanceBar } from "@/components/provenance";
import { PageHeader } from "@/components/shell";
import { Drawer } from "@/components/ui/overlay";
import { Badge, Button, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination, type SortState } from "@/components/ui/table";
import { api, buildQuery, fetcher, waitForJob } from "@/lib/api";
import {
  formatCount,
  formatDate,
  formatDateTime,
  formatPosition,
  formatRate,
  formatRelativeTime,
  humanise,
  NO_DATA,
  pathOf,
  truncate,
} from "@/lib/format";
import type { CrawlRun, CrawlSummary, PageDetail, PageRow, Paginated } from "@/lib/types";

const LIMIT = 50;

export default function PagesPage() {
  const { activeSite, can, toast } = useApp();
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [indexableFilter, setIndexableFilter] = useState("");
  const [descriptionFilter, setDescriptionFilter] = useState("");
  const [issueFilter, setIssueFilter] = useState("");
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState<SortState>({ sort: "url", order: "asc" });
  const [openPageId, setOpenPageId] = useState<string | null>(null);
  const [crawlBusy, setCrawlBusy] = useState(false);
  const [crawlError, setCrawlError] = useState<unknown>(null);
  const [crawlProgress, setCrawlProgress] = useState<string | null>(null);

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
    status_code: statusFilter || undefined,
    indexable: indexableFilter || undefined,
    has_description: descriptionFilter || undefined,
    issue: issueFilter || undefined,
    with_metrics: true,
  });

  const key = activeSite ? `/sites/${activeSite.id}/pages${query}` : null;
  const { data, error, isLoading, mutate } = useSWR<Paginated<PageRow>>(key, fetcher, {
    revalidateOnFocus: false,
    keepPreviousData: true,
  });

  const summaryKey = activeSite ? `/sites/${activeSite.id}/crawl-summary` : null;
  const summaryQuery = useSWR<CrawlSummary>(summaryKey, fetcher, { revalidateOnFocus: false });

  const crawlsKey = activeSite ? `/sites/${activeSite.id}/crawls?limit=5` : null;
  const crawlsQuery = useSWR<CrawlRun[]>(crawlsKey, fetcher, {
    refreshInterval: crawlBusy ? 2000 : 0,
  });

  const issueOptions = useMemo(
    () => Object.entries(summaryQuery.data?.issue_counts ?? {}).slice(0, 25),
    [summaryQuery.data],
  );

  async function startCrawl() {
    if (!activeSite) return;
    setCrawlBusy(true);
    setCrawlError(null);
    setCrawlProgress("Queued");
    try {
      const run = await api.post<CrawlRun>(`/sites/${activeSite.id}/crawls`, {});
      if (run.job_run_id) {
        const outcome = await waitForJob(run.job_run_id, (job) =>
          setCrawlProgress(job.progress_message ?? job.status),
        );
        if (outcome.status === "succeeded") {
          toast({
            tone: "success",
            title: "Crawl finished",
            description: `${outcome.result.pages_fetched ?? 0} pages fetched`,
          });
        } else {
          toast({
            tone: outcome.status === "cancelled" ? "info" : "error",
            title: `Crawl ${outcome.status}`,
            description: outcome.error ?? undefined,
          });
        }
      }
      await Promise.all([mutate(), summaryQuery.mutate(), crawlsQuery.mutate()]);
    } catch (caught) {
      setCrawlError(caught);
    } finally {
      setCrawlBusy(false);
      setCrawlProgress(null);
    }
  }

  async function cancelCrawl(run: CrawlRun) {
    if (!activeSite) return;
    try {
      await api.post(`/sites/${activeSite.id}/crawls/${run.id}/cancel`);
      toast({ tone: "info", title: "Cancellation requested" });
      await crawlsQuery.mutate();
    } catch (caught) {
      setCrawlError(caught);
    }
  }

  const running = crawlsQuery.data?.find((run) => ["queued", "running", "cancelling"].includes(run.status));

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Pages" />
        <Panel>
          <EmptyState title="Select a website" description="Choose a website from the switcher to see its page inventory." />
        </Panel>
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Pages"
        description="The page inventory RankSEO's crawler built, with on-page SEO signals and a clear separation between crawl eligibility, inferred indexability and Google's own index status."
        actions={
          <>
            <a href={`/api/v1/sites/${activeSite.id}/pages-export`} download>
              <Button>Export CSV</Button>
            </a>
            {running ? (
              <Button variant="danger" onClick={() => cancelCrawl(running)}>
                Cancel crawl
              </Button>
            ) : (
              <Button
                variant="primary"
                onClick={startCrawl}
                loading={crawlBusy}
                disabled={!can("editor") || !activeSite.is_verified}
                title={
                  activeSite.is_verified
                    ? undefined
                    : "Verify ownership of this website before crawling it"
                }
              >
                Start crawl
              </Button>
            )}
          </>
        }
      />

      {!activeSite.is_verified ? (
        <Notice tone="warning" className="mb-4" title="Crawling is blocked">
          This website has not been verified, so RankSEO will not fetch it. Verify ownership from the
          Websites screen first.
        </Notice>
      ) : null}

      {crawlProgress ? (
        <Notice tone="info" className="mb-4" title="Crawl in progress">
          {crawlProgress}
        </Notice>
      ) : null}
      {crawlError ? (
        <div className="mb-4">
          <InlineError error={crawlError} />
        </div>
      ) : null}

      <div className="mb-4 grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Panel className="lg:col-span-2">
          <PanelHeader title="Crawl history" description="The last five crawls of this website" />
          {crawlsQuery.isLoading ? (
            <TableSkeleton rows={3} columns={5} />
          ) : (crawlsQuery.data ?? []).length === 0 ? (
            <EmptyState
              title="No crawls yet"
              description="Start a crawl to build the page inventory. Default budget: 1,000 pages at 2 requests per second, respecting robots.txt."
            />
          ) : (
            <DataTable
              caption="Crawl history"
              rows={crawlsQuery.data ?? []}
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
                    <Badge
                      tone={
                        run.status === "succeeded"
                          ? "positive"
                          : run.status === "failed"
                            ? "negative"
                            : run.status === "cancelled"
                              ? "neutral"
                              : "accent"
                      }
                    >
                      {humanise(run.status)}
                      {run.job_progress !== null && run.status === "running"
                        ? ` ${Math.round(run.job_progress * 100)}%`
                        : ""}
                    </Badge>
                  ),
                },
                {
                  key: "fetched",
                  header: "Fetched",
                  align: "right",
                  render: (run) => formatCount(run.pages_fetched),
                },
                {
                  key: "failed",
                  header: "Failed",
                  align: "right",
                  hideOnMobile: true,
                  render: (run) => formatCount(run.pages_failed),
                },
                {
                  key: "blocked",
                  header: "Blocked",
                  align: "right",
                  hideOnMobile: true,
                  render: (run) => (
                    <Cell title="Blocked by robots.txt, scope rules or the SSRF guard">
                      {formatCount(run.pages_blocked)}
                    </Cell>
                  ),
                },
                {
                  key: "message",
                  header: "Detail",
                  hideOnMobile: true,
                  render: (run) => (
                    <Cell muted>
                      {run.error
                        ? truncate(run.error, 60)
                        : run.job_message ?? (run.issues_summary.notes?.[0] ?? NO_DATA)}
                    </Cell>
                  ),
                },
              ]}
            />
          )}
        </Panel>

        <Panel>
          <PanelHeader title="Inventory health" />
          {summaryQuery.isLoading ? (
            <TableSkeleton rows={4} columns={2} />
          ) : (
            <>
              <dl className="divide-y divide-line">
                <div className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="text-xs text-ink-muted">Active pages</dt>
                  <dd className="text-sm font-medium text-ink">
                    {formatCount(summaryQuery.data?.pages_active)}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="text-xs text-ink-muted">
                    Inferred indexable
                    <span className="mt-0.5 block text-2xs text-ink-subtle">
                      Our heuristic, not Google&rsquo;s index
                    </span>
                  </dt>
                  <dd className="text-sm text-ink">
                    {formatCount(summaryQuery.data?.pages_inferred_indexable)}
                  </dd>
                </div>
              </dl>
              {issueOptions.length > 0 ? (
                <div className="border-t border-line px-4 py-3">
                  <p className="text-2xs tracking-wide text-ink-subtle uppercase">Most common issues</p>
                  <ul className="mt-2 flex flex-col gap-1.5">
                    {issueOptions.slice(0, 6).map(([issue, count]) => (
                      <li key={issue}>
                        <button
                          type="button"
                          onClick={() => {
                            setIssueFilter(issue);
                            setOffset(0);
                          }}
                          className="flex w-full items-baseline justify-between gap-3 text-xs text-ink-muted hover:text-accent"
                        >
                          <span className="truncate text-left">{humanise(issue)}</span>
                          <span className="font-mono">{formatCount(count)}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </>
          )}
        </Panel>
      </div>

      <Panel>
        <PanelHeader
          title="Page inventory"
          description={data ? `${formatCount(data.meta.total)} pages match the current filters` : undefined}
        />
        <div className="flex flex-wrap items-end gap-2 border-b border-line px-4 py-3">
          <div className="min-w-48 flex-1">
            <label className="sr-only" htmlFor="page-search">
              Search pages
            </label>
            <Input
              id="page-search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search URL, title or H1"
              type="search"
            />
          </div>
          <div>
            <label className="sr-only" htmlFor="status-filter">
              HTTP status
            </label>
            <Select
              id="status-filter"
              value={statusFilter}
              onChange={(event) => {
                setStatusFilter(event.target.value);
                setOffset(0);
              }}
            >
              <option value="">Any status</option>
              <option value="200">200 OK</option>
              <option value="301">301 moved</option>
              <option value="404">404 not found</option>
              <option value="500">500 error</option>
            </Select>
          </div>
          <div>
            <label className="sr-only" htmlFor="indexable-filter">
              Inferred indexability
            </label>
            <Select
              id="indexable-filter"
              value={indexableFilter}
              onChange={(event) => {
                setIndexableFilter(event.target.value);
                setOffset(0);
              }}
            >
              <option value="">Any indexability</option>
              <option value="true">Inferred indexable</option>
              <option value="false">Not inferred indexable</option>
            </Select>
          </div>
          <div>
            <label className="sr-only" htmlFor="description-filter">
              Meta description
            </label>
            <Select
              id="description-filter"
              value={descriptionFilter}
              onChange={(event) => {
                setDescriptionFilter(event.target.value);
                setOffset(0);
              }}
            >
              <option value="">Any description</option>
              <option value="false">Missing description</option>
              <option value="true">Has description</option>
            </Select>
          </div>
          {issueFilter ? (
            <Button size="sm" onClick={() => setIssueFilter("")}>
              Issue: {humanise(issueFilter)} ✕
            </Button>
          ) : null}
          {(search || statusFilter || indexableFilter || descriptionFilter || issueFilter) ? (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setSearch("");
                setStatusFilter("");
                setIndexableFilter("");
                setDescriptionFilter("");
                setIssueFilter("");
                setOffset(0);
              }}
            >
              Clear all
            </Button>
          ) : null}
        </div>

        {error ? (
          <ErrorState error={error} onRetry={() => mutate()} />
        ) : isLoading && !data ? (
          <TableSkeleton rows={10} columns={7} />
        ) : (
          <>
            <DataTable
              caption="Page inventory"
              rows={data?.items ?? []}
              rowKey={(page) => page.id}
              sort={sort}
              onSortChange={(next) => {
                setSort(next);
                setOffset(0);
              }}
              onRowClick={(page) => setOpenPageId(page.id)}
              emptyState={
                <EmptyState
                  title="No pages match these filters"
                  description="Clear the filters, or run a crawl if the inventory is empty."
                />
              }
              columns={[
                {
                  key: "url",
                  header: "Path",
                  sortKey: "url",
                  render: (page) => (
                    <div className="min-w-0">
                      <span className="block truncate font-mono text-xs text-ink" title={page.url}>
                        {pathOf(page.url)}
                      </span>
                      <span className="block truncate text-2xs text-ink-subtle">
                        {page.title ?? "No title"}
                      </span>
                    </div>
                  ),
                },
                {
                  key: "status",
                  header: "Status",
                  sortKey: "status_code",
                  align: "right",
                  render: (page) => (
                    <Badge
                      tone={
                        page.status_code === null
                          ? "neutral"
                          : page.status_code < 300
                            ? "positive"
                            : page.status_code < 400
                              ? "caution"
                              : "negative"
                      }
                    >
                      {page.status_code ?? "—"}
                    </Badge>
                  ),
                },
                {
                  key: "indexable",
                  header: "Indexable",
                  hideOnMobile: true,
                  render: (page) =>
                    page.inferred_indexable === null ? (
                      <Badge tone="neutral" title="Not enough signals">
                        Unknown
                      </Badge>
                    ) : page.inferred_indexable ? (
                      <Badge tone="positive" title="Inferred from this page's own signals">
                        Inferred yes
                      </Badge>
                    ) : (
                      <Badge tone="caution" title={page.indexability_reasons.join(", ")}>
                        Inferred no
                      </Badge>
                    ),
                },
                {
                  key: "clicks",
                  header: "Clicks 28d",
                  align: "right",
                  render: (page) => formatCount(page.clicks_28d),
                },
                {
                  key: "impressions",
                  header: "Impr. 28d",
                  align: "right",
                  hideOnMobile: true,
                  render: (page) => formatCount(page.impressions_28d),
                },
                {
                  key: "ctr",
                  header: "CTR",
                  align: "right",
                  hideOnMobile: true,
                  render: (page) => formatRate(page.ctr_28d),
                },
                {
                  key: "words",
                  header: "Words",
                  sortKey: "word_count",
                  align: "right",
                  hideOnMobile: true,
                  render: (page) => formatCount(page.word_count),
                },
                {
                  key: "issues",
                  header: "Issues",
                  align: "right",
                  render: (page) =>
                    page.issues.length === 0 ? (
                      <Cell muted>—</Cell>
                    ) : (
                      <Badge tone={page.issues.length > 2 ? "caution" : "neutral"} title={page.issues.join(", ")}>
                        {page.issues.length}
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
                onOffsetChange={setOffset}
                label="pages"
              />
            ) : null}
          </>
        )}
      </Panel>

      <PageDetailDrawer
        siteId={activeSite.id}
        pageId={openPageId}
        onClose={() => setOpenPageId(null)}
      />
    </>
  );
}

function PageDetailDrawer({
  siteId,
  pageId,
  onClose,
}: {
  siteId: string;
  pageId: string | null;
  onClose: () => void;
}) {
  const key = pageId ? `/sites/${siteId}/pages/${pageId}` : null;
  const { data, error, isLoading } = useSWR<PageDetail>(key, fetcher, { revalidateOnFocus: false });

  return (
    <Drawer
      open={Boolean(pageId)}
      onClose={onClose}
      title={data ? pathOf(data.page.url) : "Page"}
      subtitle={data?.page.url}
      width="max-w-3xl"
    >
      {error ? (
        <ErrorState error={error} />
      ) : isLoading || !data ? (
        <TableSkeleton rows={8} columns={2} />
      ) : (
        <div className="flex flex-col gap-4 p-4">
          <ProvenanceBar provenance={data.provenance} />

          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Index status
            </h3>
            <dl className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <div className="rounded-[5px] border border-line p-3">
                <dt className="text-2xs text-ink-subtle">Crawl eligible</dt>
                <dd className="mt-1 text-sm text-ink">
                  {data.page.crawl_eligible ? "Yes" : `No — ${humanise(data.page.crawl_block_reason)}`}
                </dd>
                <p className="mt-1 text-2xs text-ink-subtle">Allowed by scope and robots.txt</p>
              </div>
              <div className="rounded-[5px] border border-line p-3">
                <dt className="text-2xs text-ink-subtle">Inferred indexable</dt>
                <dd className="mt-1 text-sm text-ink">
                  {data.page.inferred_indexable === null
                    ? "Unknown"
                    : data.page.inferred_indexable
                      ? "Yes"
                      : "No"}
                </dd>
                <p className="mt-1 text-2xs text-ink-subtle">
                  {data.page.indexability_reasons.map(humanise).join("; ") || "No signals"}
                </p>
              </div>
              <div className="rounded-[5px] border border-caution/30 bg-caution-soft p-3">
                <dt className="text-2xs text-caution">Google index status</dt>
                <dd className="mt-1 text-sm text-caution">{humanise(data.page.google_index_status)}</dd>
                <p className="mt-1 text-2xs text-caution/80">
                  Only ever set from an authoritative Google source. An HTTP 200 is not evidence of
                  indexing.
                </p>
              </div>
            </dl>
          </section>

          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              On-page signals
            </h3>
            <dl className="divide-y divide-line rounded-[5px] border border-line">
              {[
                ["Title", data.page.title, data.page.title ? `${data.page.title.length} characters` : null],
                [
                  "Meta description",
                  data.page.meta_description,
                  data.page.meta_description ? `${data.page.meta_description.length} characters` : null,
                ],
                ["H1", data.page.h1, null],
                ["Canonical", data.page.canonical_url, data.page.is_canonical_self === false ? "Points elsewhere" : null],
                ["Robots meta", data.page.robots_meta, null],
                ["X-Robots-Tag", data.page.x_robots_tag, null],
                ["Word count", data.page.word_count === null ? null : String(data.page.word_count), null],
                [
                  "Structured data",
                  data.page.has_json_ld ? data.page.json_ld_types.join(", ") || "Present" : null,
                  data.page.json_ld_valid === false ? "Invalid JSON-LD" : null,
                ],
                ["Internal links out", String(data.page.internal_link_count), null],
                ["Internal links in", String(data.page.inbound_internal_links), null],
                ["Response time", data.page.response_time_ms === null ? null : `${data.page.response_time_ms} ms`, null],
                ["Last crawled", data.page.last_crawled_at ? formatDateTime(data.page.last_crawled_at) : null, null],
              ].map(([label, value, hint]) => (
                <div key={String(label)} className="flex flex-col gap-0.5 px-3 py-2 sm:flex-row sm:gap-4">
                  <dt className="w-40 shrink-0 text-xs text-ink-muted">{label}</dt>
                  <dd className="min-w-0 flex-1 text-xs break-words text-ink">
                    {value ?? <span className="text-ink-subtle">Not set</span>}
                    {hint ? <span className="ml-2 text-2xs text-ink-subtle">({hint})</span> : null}
                  </dd>
                </div>
              ))}
            </dl>
          </section>

          {data.page.issues.length > 0 ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Crawl findings
              </h3>
              <div className="flex flex-wrap gap-1.5">
                {data.page.issues.map((issue) => (
                  <Badge key={issue} tone="caution">
                    {humanise(issue)}
                  </Badge>
                ))}
              </div>
            </section>
          ) : null}

          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Top queries for this page
            </h3>
            {data.top_queries.length === 0 ? (
              <p className="text-xs text-ink-muted">
                No query-level data for this page in the current window.
              </p>
            ) : (
              <DataTable
                caption="Top queries for this page"
                rows={data.top_queries}
                rowKey={(row) => row.query}
                columns={[
                  { key: "query", header: "Query", render: (row) => <Cell>{row.query}</Cell> },
                  { key: "clicks", header: "Clicks", align: "right", render: (row) => formatCount(row.clicks) },
                  {
                    key: "impressions",
                    header: "Impr.",
                    align: "right",
                    render: (row) => formatCount(row.impressions),
                  },
                  { key: "ctr", header: "CTR", align: "right", render: (row) => formatRate(row.ctr) },
                  {
                    key: "position",
                    header: "Pos.",
                    align: "right",
                    render: (row) => formatPosition(row.avg_position),
                  },
                ]}
              />
            )}
          </section>

          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Snapshot history
            </h3>
            {data.snapshots.length === 0 ? (
              <p className="text-xs text-ink-muted">No snapshots recorded.</p>
            ) : (
              <DataTable
                caption="Snapshot history"
                rows={data.snapshots}
                rowKey={(snapshot) => snapshot.id}
                columns={[
                  {
                    key: "captured",
                    header: "Captured",
                    render: (snapshot) => <Cell muted>{formatDate(snapshot.captured_at)}</Cell>,
                  },
                  {
                    key: "status",
                    header: "Status",
                    align: "right",
                    render: (snapshot) => snapshot.status_code ?? NO_DATA,
                  },
                  {
                    key: "title",
                    header: "Title",
                    render: (snapshot) => <Cell muted>{truncate(snapshot.title, 44)}</Cell>,
                  },
                  {
                    key: "fingerprint",
                    header: "Content",
                    hideOnMobile: true,
                    render: (snapshot) => (
                      <Cell mono muted title="Content fingerprint; a change means the page text changed">
                        {snapshot.content_fingerprint?.slice(0, 10) ?? NO_DATA}
                      </Cell>
                    ),
                  },
                  {
                    key: "issues",
                    header: "Issues",
                    align: "right",
                    render: (snapshot) => formatCount(snapshot.issues.length),
                  },
                ]}
              />
            )}
          </section>

          {data.visible_text_excerpt ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Extracted text (bounded excerpt)
              </h3>
              <p className="max-h-48 overflow-y-auto rounded-[5px] border border-line bg-surface-sunken p-3 text-xs leading-5 text-ink-muted">
                {data.visible_text_excerpt}
              </p>
            </section>
          ) : null}
        </div>
      )}
    </Drawer>
  );
}
