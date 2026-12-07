"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Panel, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { api, buildQuery, fetcher } from "@/lib/api";
import { humanise, pathOf } from "@/lib/format";
import type { InternalLinkRecommendation, LinkGraphStats, Paginated } from "@/lib/types";

const LIMIT = 50;

export default function InternalLinkingPage() {
  const { activeSite, can, toast } = useApp();
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Internal Linking" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view internal linking opportunities." />
      </>
    );
  }

  const siteId = activeSite.id;
  const statsQuery = useSWR<LinkGraphStats>(`/sites/${siteId}/content/linking-stats`, (p: string) => fetcher<LinkGraphStats>(p));
  const query = buildQuery({ limit: LIMIT, offset, status: status || undefined });
  const recsQuery = useSWR<Paginated<InternalLinkRecommendation>>(
    `/sites/${siteId}/content/linking${query}`,
    (p: string) => fetcher<Paginated<InternalLinkRecommendation>>(p),
    { revalidateOnFocus: false, keepPreviousData: true },
  );

  async function setLinkStatus(id: string, next: string) {
    try {
      await api.patch(`/sites/${siteId}/content/linking/${id}`, { status: next });
      toast({ tone: "success", title: `Moved to ${humanise(next)}.` });
      recsQuery.mutate();
    } catch (err) {
      toast({ tone: "error", title: "Could not update", description: err instanceof Error ? err.message : undefined });
    }
  }

  const stats = statsQuery.data;

  return (
    <>
      <PageHeader
        title="Internal Linking"
        description="Suggestion-only: links are recommended from topically similar pages to weakly-linked ones, never written to the live site automatically."
      />

      {stats ? (
        <div className="grid grid-cols-2 gap-3 p-4 sm:grid-cols-4">
          <Panel className="flex flex-col items-center justify-center py-5">
            <span className="text-2xl font-semibold text-ink">{stats.page_count}</span>
            <span className="mt-1 text-xs text-ink-subtle">Active pages</span>
          </Panel>
          <Panel className="flex flex-col items-center justify-center py-5">
            <span className="text-2xl font-semibold text-ink">{stats.orphan_candidates}</span>
            <span className="mt-1 text-xs text-ink-subtle">Orphan candidates</span>
          </Panel>
          <Panel className="flex flex-col items-center justify-center py-5">
            <span className="text-2xl font-semibold text-ink">{stats.avg_inbound_links}</span>
            <span className="mt-1 text-xs text-ink-subtle">Avg. inbound links</span>
          </Panel>
          <Panel className="flex flex-col items-center justify-center py-5">
            <span className="text-2xl font-semibold text-ink">{stats.max_depth}</span>
            <span className="mt-1 text-xs text-ink-subtle">Max crawl depth</span>
          </Panel>
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2 px-4 py-2">
        <Select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          <option value="">All statuses</option>
          {["new", "reviewing", "accepted", "dismissed"].map((s) => (
            <option key={s} value={s}>{humanise(s)}</option>
          ))}
        </Select>
      </div>

      {recsQuery.isLoading ? (
        <TableSkeleton rows={8} columns={6} />
      ) : recsQuery.error ? (
        <ErrorState error={recsQuery.error} onRetry={() => recsQuery.mutate()} />
      ) : !recsQuery.data || recsQuery.data.items.length === 0 ? (
        <EmptyState title="No internal link recommendations" description="Run Content Intelligence to generate recommendations for weakly-linked pages." />
      ) : (
        <Panel className="mt-1">
          <DataTable
            caption="Internal link recommendations"
            rows={recsQuery.data.items}
            rowKey={(row) => row.id}
            columns={[
              { key: "from", header: "From", render: (row) => <Cell>{pathOf(row.source_page_url)}</Cell> },
              { key: "to", header: "To", render: (row) => <Cell title={row.destination_page_url}>{pathOf(row.destination_page_url)}</Cell> },
              { key: "anchor", header: "Suggested anchor", render: (row) => <Cell muted>{row.suggested_anchor_text}</Cell>, hideOnMobile: true },
              { key: "similarity", header: "Similarity", render: (row) => <Cell>{Math.round(row.topic_similarity * 100)}%</Cell> },
              { key: "status", header: "Status", render: (row) => <Badge tone={row.status === "accepted" ? "positive" : row.status === "dismissed" ? "neutral" : "accent"}>{humanise(row.status)}</Badge> },
              {
                key: "actions", header: "", render: (row) => (
                  can("editor") && row.status !== "accepted" && row.status !== "dismissed" ? (
                    <div className="flex gap-1">
                      <Button size="sm" variant="primary" onClick={() => setLinkStatus(row.id, "accepted")}>Accept</Button>
                      <Button size="sm" onClick={() => setLinkStatus(row.id, "dismissed")}>Dismiss</Button>
                    </div>
                  ) : null
                ),
              },
            ]}
          />
          <Pagination total={recsQuery.data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="recommendations" />
        </Panel>
      )}
    </>
  );
}
