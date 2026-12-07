"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { api, buildQuery, fetcher } from "@/lib/api";
import { formatRelativeTime, humanise, NO_DATA, pathOf } from "@/lib/format";
import type { ContentGapBrief, Opportunity, Paginated } from "@/lib/types";

const LIMIT = 50;

export default function ContentIntelligencePage() {
  const { activeSite, can, toast } = useApp();
  const [gapStatus, setGapStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Content Intelligence" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view content opportunities." />
      </>
    );
  }

  const siteId = activeSite.id;
  const gapsQuery = buildQuery({ limit: LIMIT, offset, status: gapStatus || undefined });
  const gaps = useSWR<Paginated<ContentGapBrief>>(
    `/sites/${siteId}/content/gaps${gapsQuery}`,
    (p: string) => fetcher<Paginated<ContentGapBrief>>(p),
    { revalidateOnFocus: false, keepPreviousData: true },
  );
  const decay = useSWR<Paginated<Opportunity>>(
    `/sites/${siteId}/opportunities${buildQuery({ limit: 20, type: "content_decay" })}`,
    (p: string) => fetcher<Paginated<Opportunity>>(p),
  );

  async function runNow() {
    setRunning(true);
    try {
      await api.post(`/sites/${siteId}/content/runs`, {});
      toast({ tone: "success", title: "Content intelligence run queued." });
    } catch (err) {
      toast({ tone: "error", title: "Could not queue run", description: err instanceof Error ? err.message : undefined });
    } finally {
      setRunning(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Content Intelligence"
        description="Confirmed gaps between what a page ranks for and what it actually covers, plus page-level decay diagnoses — never a fabricated opportunity from keyword volume alone."
        actions={
          <Button variant="primary" disabled={!can("editor")} loading={running} onClick={runNow}>
            Run now
          </Button>
        }
      />

      <Panel className="m-4">
        <PanelHeader title="Content decay diagnoses" description="Page-level decline, classified by cause. A diagnosis, never a confirmed root cause without review." />
        {decay.isLoading ? (
          <TableSkeleton rows={3} columns={3} />
        ) : !decay.data || decay.data.items.length === 0 ? (
          <div className="p-4"><EmptyState title="No content decay detected" description="Run content intelligence after enough search history exists." /></div>
        ) : (
          <DataTable
            caption="Content decay"
            rows={decay.data.items}
            rowKey={(row) => row.id}
            columns={[
              { key: "page", header: "Page", render: (row) => <Cell title={row.page_url ?? undefined}>{pathOf(row.page_url)}</Cell> },
              { key: "cause", header: "Cause", render: (row) => <Badge tone="caution">{humanise(row.reason_codes[0] ?? "")}</Badge> },
              { key: "explanation", header: "Explanation", render: (row) => <Cell muted>{row.explanation}</Cell>, hideOnMobile: true },
              { key: "updated", header: "Updated", render: (row) => <Cell muted>{formatRelativeTime(row.updated_at)}</Cell> },
            ]}
          />
        )}
      </Panel>

      <div className="flex flex-wrap gap-2 px-4 py-2">
        <Select value={gapStatus} onChange={(e) => { setGapStatus(e.target.value); setOffset(0); }}>
          <option value="">All statuses</option>
          {["new", "reviewing", "drafted", "dismissed"].map((s) => (
            <option key={s} value={s}>{humanise(s)}</option>
          ))}
        </Select>
      </div>

      {gaps.isLoading ? (
        <TableSkeleton rows={8} columns={5} />
      ) : gaps.error ? (
        <ErrorState error={gaps.error} onRetry={() => gaps.mutate()} />
      ) : !gaps.data || gaps.data.items.length === 0 ? (
        <EmptyState title="No content gaps found" description="Gaps appear once a cluster has real impressions and the matched page's own content does not cover its terms." />
      ) : (
        <Panel className="mt-1">
          <DataTable
            caption="Content gap briefs"
            rows={gaps.data.items}
            rowKey={(row) => row.id}
            columns={[
              { key: "cluster", header: "Query cluster", render: (row) => <Cell title={row.page_url}>{row.cluster_label}</Cell> },
              { key: "page", header: "Page", render: (row) => <Cell muted>{pathOf(row.page_url)}</Cell>, hideOnMobile: true },
              { key: "coverage", header: "Coverage", render: (row) => <Cell muted>{Math.round(row.coverage_score * 100)}%</Cell> },
              { key: "priority", header: "Priority", render: (row) => <Cell>{Math.round(row.priority)}</Cell> },
              { key: "status", header: "Status", render: (row) => <Badge tone={row.status === "dismissed" ? "neutral" : "accent"}>{humanise(row.status)}</Badge> },
              { key: "open", header: "", render: (row) => <Button size="sm" onClick={() => setOpenId(row.id)}>Open</Button> },
            ]}
          />
          <Pagination total={gaps.data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="briefs" />
        </Panel>
      )}

      {openId ? (
        <GapDrawer siteId={siteId} gapId={openId} canEdit={can("editor")} onClose={() => setOpenId(null)} onChanged={() => gaps.mutate()} toast={toast} items={gaps.data?.items ?? []} />
      ) : null}
    </>
  );
}

function GapDrawer({
  siteId, gapId, canEdit, onClose, onChanged, toast, items,
}: {
  siteId: string;
  gapId: string;
  canEdit: boolean;
  onClose: () => void;
  onChanged: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
  items: ContentGapBrief[];
}) {
  const [busy, setBusy] = useState(false);
  const brief = items.find((i) => i.id === gapId);

  async function move(next: string) {
    setBusy(true);
    try {
      await api.patch(`/sites/${siteId}/content/gaps/${gapId}`, { status: next });
      toast({ tone: "success", title: `Moved to ${humanise(next)}.` });
      onChanged();
      onClose();
    } catch (err) {
      toast({ tone: "error", title: "Could not update", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  if (!brief) return null;

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-ink/20" onClick={onClose}>
      <div className="h-full w-full max-w-xl overflow-y-auto bg-surface shadow-xl" onClick={(e) => e.stopPropagation()}>
        <PanelHeader title={brief.cluster_label} description={pathOf(brief.page_url)} actions={<Button size="sm" onClick={onClose}>Close</Button>} />
        <div className="space-y-4 p-4 text-sm">
          <p className="text-ink-muted">{brief.existing_coverage_summary}</p>
          {brief.missing_terms.length > 0 ? (
            <div>
              <p className="mb-1 text-xs font-medium text-ink-subtle">Missing terms</p>
              <div className="flex flex-wrap gap-1">
                {brief.missing_terms.map((t) => <Badge key={t} tone="caution">{t}</Badge>)}
              </div>
            </div>
          ) : null}
          {brief.suggested_headings.length > 0 ? (
            <div>
              <p className="mb-1 text-xs font-medium text-ink-subtle">Suggested headings</p>
              <ul className="list-inside list-disc text-ink-muted">
                {brief.suggested_headings.map((h) => <li key={h}>{h}</li>)}
              </ul>
            </div>
          ) : null}
          {brief.missing_questions.length > 0 ? (
            <div>
              <p className="mb-1 text-xs font-medium text-ink-subtle">Questions to answer</p>
              <ul className="list-inside list-disc text-ink-muted">
                {brief.missing_questions.map((q) => <li key={q}>{q}</li>)}
              </ul>
            </div>
          ) : null}
          <p className="text-xs text-ink-subtle">Confidence: {brief.confidence} · Priority: {Math.round(brief.priority)}{brief.priority === 0 ? ` (${NO_DATA})` : ""}</p>
          {canEdit ? (
            <div className="flex flex-wrap gap-2 border-t border-line pt-3">
              {(["reviewing", "drafted", "dismissed"] as const).filter((s) => s !== brief.status).map((next) => (
                <Button key={next} size="sm" loading={busy} onClick={() => move(next)}>{humanise(next)}</Button>
              ))}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
