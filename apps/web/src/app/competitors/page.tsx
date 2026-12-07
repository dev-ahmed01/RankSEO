"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Field, Input, Panel, PanelHeader, Textarea } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher } from "@/lib/api";
import { formatRelativeTime, humanise } from "@/lib/format";
import type { CompetitorDomain, CompetitorPageSnapshot, Paginated } from "@/lib/types";

export default function CompetitorsPage() {
  const { activeSite, can, toast } = useApp();
  const [createOpen, setCreateOpen] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Competitors" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to manage competitors." />
      </>
    );
  }

  const siteId = activeSite.id;
  const query = useSWR<CompetitorDomain[]>(`/sites/${siteId}/competitors`, (p: string) => fetcher<CompetitorDomain[]>(p));

  async function monitorNow(id: string) {
    try {
      await api.post(`/sites/${siteId}/competitors/${id}/monitor`, {});
      toast({ tone: "success", title: "Monitoring queued." });
    } catch (err) {
      toast({ tone: "error", title: "Could not queue monitoring", description: err instanceof Error ? err.message : undefined });
    }
  }

  return (
    <>
      <PageHeader
        title="Competitors"
        description="Monitors only publicly accessible pages you register, through the same SSRF-protected fetch path the site crawler uses. A competitor having a page is not evidence it ranks, converts, or drives any traffic."
        actions={<Button variant="primary" disabled={!can("editor")} onClick={() => setCreateOpen(true)}>Register competitor</Button>}
      />

      {query.isLoading ? (
        <TableSkeleton rows={4} columns={5} />
      ) : query.error ? (
        <ErrorState error={query.error} onRetry={() => query.mutate()} />
      ) : !query.data || query.data.length === 0 ? (
        <EmptyState title="No competitors registered" description="Register a competitor domain to monitor its publicly accessible pages." />
      ) : (
        <Panel className="m-4">
          <DataTable
            caption="Competitors"
            rows={query.data}
            rowKey={(row) => row.id}
            columns={[
              { key: "name", header: "Name", render: (row) => <Cell title={row.domain}>{row.name}</Cell> },
              { key: "domain", header: "Domain", render: (row) => <Cell muted>{row.domain}</Cell>, hideOnMobile: true },
              { key: "frequency", header: "Frequency", render: (row) => <Badge tone="neutral">{humanise(row.monitoring_frequency)}</Badge> },
              { key: "last", header: "Last monitored", render: (row) => <Cell muted>{row.last_monitored_at ? formatRelativeTime(row.last_monitored_at) : "Never"}</Cell> },
              {
                key: "actions", header: "", render: (row) => (
                  <div className="flex gap-1">
                    <Button size="sm" disabled={!can("editor")} onClick={() => monitorNow(row.id)}>Monitor now</Button>
                    <Button size="sm" onClick={() => setOpenId(row.id)}>Snapshots</Button>
                  </div>
                ),
              },
            ]}
          />
        </Panel>
      )}

      {createOpen ? (
        <CreateCompetitorPanel siteId={siteId} onCreated={() => { setCreateOpen(false); query.mutate(); }} onClose={() => setCreateOpen(false)} toast={toast} />
      ) : null}
      {openId ? <SnapshotsDrawer siteId={siteId} competitorId={openId} onClose={() => setOpenId(null)} /> : null}
    </>
  );
}

function CreateCompetitorPanel({ siteId, onCreated, onClose, toast }: {
  siteId: string;
  onCreated: () => void;
  onClose: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
}) {
  const [name, setName] = useState("");
  const [domain, setDomain] = useState("");
  const [scope, setScope] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (!name.trim() || !domain.trim()) {
      toast({ tone: "error", title: "Name and domain are required." });
      return;
    }
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/competitors`, {
        name: name.trim(), domain: domain.trim(),
        monitoring_scope: scope.split("\n").map((s) => s.trim()).filter(Boolean),
      });
      toast({ tone: "success", title: "Competitor registered." });
      onCreated();
    } catch (err) {
      toast({ tone: "error", title: "Could not register competitor", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel className="m-4">
      <PanelHeader title="Register competitor" actions={<Button size="sm" onClick={onClose}>Close</Button>} />
      <div className="grid gap-4 p-4 sm:grid-cols-2">
        <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Rival Co" /></Field>
        <Field label="Domain"><Input value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="rival.com" /></Field>
        <Field label="Pages to monitor (one URL per line, up to 20)" hint="Only publicly accessible URLs you list here are ever fetched.">
          <Textarea rows={4} value={scope} onChange={(e) => setScope(e.target.value)} placeholder="/services\n/pricing" />
        </Field>
      </div>
      <div className="flex justify-end gap-2 border-t border-line px-4 py-3">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={submit}>Register</Button>
      </div>
    </Panel>
  );
}

function SnapshotsDrawer({ siteId, competitorId, onClose }: { siteId: string; competitorId: string; onClose: () => void }) {
  const query = useSWR<Paginated<CompetitorPageSnapshot>>(
    `/sites/${siteId}/competitors/${competitorId}/snapshots`,
    (p: string) => fetcher<Paginated<CompetitorPageSnapshot>>(p),
  );

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-ink/20" onClick={onClose}>
      <div className="h-full w-full max-w-xl overflow-y-auto bg-surface shadow-xl" onClick={(e) => e.stopPropagation()}>
        <PanelHeader title="Competitor page snapshots" actions={<Button size="sm" onClick={onClose}>Close</Button>} />
        {query.isLoading ? (
          <div className="p-4"><TableSkeleton rows={4} columns={1} /></div>
        ) : !query.data || query.data.items.length === 0 ? (
          <div className="p-4"><EmptyState title="No snapshots yet" description="Run 'Monitor now' to fetch this competitor's registered pages." /></div>
        ) : (
          <div className="space-y-3 p-4 text-sm">
            {query.data.items.map((snap) => (
              <Panel key={snap.id} className="p-3">
                <p className="font-medium text-ink">{snap.title ?? snap.url}</p>
                <p className="text-xs text-ink-subtle">{snap.url} · {formatRelativeTime(snap.fetched_at)}</p>
                {snap.error ? <p className="mt-1 text-xs text-negative">{snap.error}</p> : null}
                {snap.changed_from_previous ? <Badge tone="caution">Changed since last fetch</Badge> : null}
              </Panel>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
