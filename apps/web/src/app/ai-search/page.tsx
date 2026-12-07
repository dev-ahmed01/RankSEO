"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Checkbox, Field, Input, Panel, PanelHeader } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { api, fetcher } from "@/lib/api";
import { formatRelativeTime, humanise, NO_DATA } from "@/lib/format";
import type { AiVisibilityObservation, GeoAeoReadiness, Paginated } from "@/lib/types";

const LIMIT = 50;
const COMPONENT_LABELS: Record<string, string> = {
  answer_coverage: "Answer coverage",
  factual_completeness: "Factual completeness",
  entity_consistency: "Entity consistency",
  content_accessibility: "Content accessibility",
  originality_evidence: "Originality & evidence",
  information_architecture: "Information architecture",
};

export default function AiSearchIntelligencePage() {
  const { activeSite, can, toast } = useApp();
  const [offset, setOffset] = useState(0);
  const [recordOpen, setRecordOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="AI Search Intelligence" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view GEO/AEO readiness." />
      </>
    );
  }

  const siteId = activeSite.id;
  const readinessQuery = useSWR<GeoAeoReadiness | null>(`/sites/${siteId}/aeo/readiness`, (p: string) => fetcher<GeoAeoReadiness | null>(p));
  const observationsQuery = useSWR<Paginated<AiVisibilityObservation>>(
    `/sites/${siteId}/aeo/observations?limit=${LIMIT}&offset=${offset}`,
    (p: string) => fetcher<Paginated<AiVisibilityObservation>>(p),
    { keepPreviousData: true },
  );

  async function syncNow() {
    setSyncing(true);
    try {
      await api.post(`/sites/${siteId}/geo/sync`, {});
      toast({ tone: "success", title: "GEO/AEO readiness recompute queued." });
    } catch (err) {
      toast({ tone: "error", title: "Could not queue recompute", description: err instanceof Error ? err.message : undefined });
    } finally {
      setSyncing(false);
    }
  }

  const readiness = readinessQuery.data;

  return (
    <>
      <PageHeader
        title="AI Search Intelligence"
        description="A content-quality readiness heuristic — not a measure of actual AI citation probability. AI visibility below is only ever what a person has actually recorded; unrecorded queries show 'Not measured', never a fabricated zero."
        actions={<Button variant="primary" disabled={!can("editor")} loading={syncing} onClick={syncNow}>Recompute readiness</Button>}
      />

      <Panel className="m-4">
        <PanelHeader title="GEO/AEO readiness" description="Reuses evidence already computed elsewhere in RankSEO (content gap coverage, technical health, business profile completeness) — not a new, unverified scoring model." />
        {readinessQuery.isLoading ? (
          <div className="p-4"><TableSkeleton rows={2} columns={4} /></div>
        ) : !readiness ? (
          <div className="p-4"><EmptyState title="Not computed yet" description="Recompute readiness to see component scores." /></div>
        ) : (
          <div className="grid grid-cols-2 gap-3 p-4 sm:grid-cols-3 lg:grid-cols-7">
            <div className="col-span-2 flex flex-col items-center justify-center rounded-[6px] border border-line py-5 sm:col-span-1">
              <span className="text-3xl font-semibold text-ink">{readiness.overall_score ?? NO_DATA}</span>
              <span className="mt-1 text-xs text-ink-subtle">Overall{readiness.is_provisional ? " (provisional)" : ""}</span>
            </div>
            {Object.entries(readiness.component_scores).map(([key, value]) => (
              <div key={key} className="flex flex-col items-center justify-center rounded-[6px] border border-line py-5">
                <span className="text-xl font-medium text-ink">{value ?? NO_DATA}</span>
                <span className="mt-1 text-center text-[11px] leading-tight text-ink-subtle">{COMPONENT_LABELS[key] ?? humanise(key)}</span>
              </div>
            ))}
          </div>
        )}
      </Panel>

      <Panel className="m-4">
        <PanelHeader
          title="AI visibility observations"
          description="User-supplied only — RankSEO never automatically scrapes consumer AI interfaces."
          actions={<Button size="sm" disabled={!can("editor")} onClick={() => setRecordOpen(true)}>Record observation</Button>}
        />
        {observationsQuery.isLoading ? (
          <div className="p-4"><TableSkeleton rows={4} columns={5} /></div>
        ) : observationsQuery.error ? (
          <div className="p-4"><ErrorState error={observationsQuery.error} onRetry={() => observationsQuery.mutate()} /></div>
        ) : !observationsQuery.data || observationsQuery.data.items.length === 0 ? (
          <div className="p-4"><EmptyState title="Not measured" description="No AI visibility observations have been recorded yet for this site." /></div>
        ) : (
          <>
            <DataTable
              caption="AI visibility observations"
              rows={observationsQuery.data.items}
              rowKey={(row) => row.id}
              columns={[
                { key: "platform", header: "Platform", render: (row) => <Badge tone="neutral">{row.source_platform}</Badge> },
                { key: "query", header: "Query", render: (row) => <Cell>{row.query}</Cell> },
                { key: "date", header: "Observed", render: (row) => <Cell muted>{formatRelativeTime(row.observed_date)}</Cell> },
                { key: "mentioned", header: "Mentioned", render: (row) => <Badge tone={row.was_mentioned ? "positive" : "neutral"}>{row.was_mentioned ? "Yes" : "No"}</Badge> },
                { key: "cited", header: "Cited", render: (row) => <Badge tone={row.was_cited ? "positive" : "neutral"}>{row.was_cited ? "Yes" : "No"}</Badge> },
              ]}
            />
            <Pagination total={observationsQuery.data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="observations" />
          </>
        )}
      </Panel>

      {recordOpen ? (
        <RecordObservationPanel siteId={siteId} onCreated={() => { setRecordOpen(false); observationsQuery.mutate(); }} onClose={() => setRecordOpen(false)} toast={toast} />
      ) : null}
    </>
  );
}

function RecordObservationPanel({ siteId, onCreated, onClose, toast }: {
  siteId: string;
  onCreated: () => void;
  onClose: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
}) {
  const [platform, setPlatform] = useState("chatgpt");
  const [query, setQuery] = useState("");
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [wasMentioned, setWasMentioned] = useState(false);
  const [wasCited, setWasCited] = useState(false);
  const [evidence, setEvidence] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (!query.trim()) {
      toast({ tone: "error", title: "A query is required." });
      return;
    }
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/aeo/observations`, {
        source_platform: platform, query: query.trim(), observed_date: date,
        was_mentioned: wasMentioned, was_cited: wasCited, evidence: evidence.trim() || null,
      });
      toast({ tone: "success", title: "Observation recorded." });
      onCreated();
    } catch (err) {
      toast({ tone: "error", title: "Could not record observation", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel className="m-4">
      <PanelHeader title="Record AI visibility observation" description="A real, manually-checked observation — never a fabricated or scraped one." actions={<Button size="sm" onClick={onClose}>Close</Button>} />
      <div className="grid gap-4 p-4 sm:grid-cols-2">
        <Field label="Platform"><Input value={platform} onChange={(e) => setPlatform(e.target.value)} placeholder="chatgpt, perplexity, google-ai-overview…" /></Field>
        <Field label="Date observed"><Input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
        <Field label="Query" hint="The exact prompt/question you checked."><Input value={query} onChange={(e) => setQuery(e.target.value)} /></Field>
        <Field label="Evidence"><Input value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder="Screenshot reference, notes…" /></Field>
        <Checkbox checked={wasMentioned} onChange={(e) => setWasMentioned(e.target.checked)} label="Site was mentioned" />
        <Checkbox checked={wasCited} onChange={(e) => setWasCited(e.target.checked)} label="A URL was cited" />
      </div>
      <div className="flex justify-end gap-2 border-t border-line px-4 py-3">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={submit}>Record</Button>
      </div>
    </Panel>
  );
}
