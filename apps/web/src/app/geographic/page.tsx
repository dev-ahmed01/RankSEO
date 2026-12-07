"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Field, Input, Panel, PanelHeader } from "@/components/ui/primitives";
import { EmptyState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher } from "@/lib/api";
import { NO_DATA } from "@/lib/format";
import type { BusinessLocation, GeographicEntity, LocalSeoAssessment } from "@/lib/types";

export default function GeographicIntelligencePage() {
  const { activeSite, can, toast } = useApp();
  const [syncing, setSyncing] = useState(false);
  const [addOpen, setAddOpen] = useState(false);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Geographic Intelligence" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view geographic coverage." />
      </>
    );
  }

  const siteId = activeSite.id;
  const entitiesQuery = useSWR<GeographicEntity[]>(`/sites/${siteId}/geo/entities`, (p: string) => fetcher<GeographicEntity[]>(p));
  const locationsQuery = useSWR<BusinessLocation[]>(`/sites/${siteId}/geo/locations`, (p: string) => fetcher<BusinessLocation[]>(p));
  const localSeoQuery = useSWR<LocalSeoAssessment | null>(`/sites/${siteId}/geo/local-seo`, (p: string) => fetcher<LocalSeoAssessment | null>(p));

  async function syncNow() {
    setSyncing(true);
    try {
      await api.post(`/sites/${siteId}/geo/sync`, {});
      toast({ tone: "success", title: "Geographic sync queued." });
    } catch (err) {
      toast({ tone: "error", title: "Could not queue sync", description: err instanceof Error ? err.message : undefined });
    } finally {
      setSyncing(false);
    }
  }

  const served = (entitiesQuery.data ?? []).filter((e) => e.is_served);
  const excluded = (entitiesQuery.data ?? []).filter((e) => e.is_excluded);
  const assessment = localSeoQuery.data;

  return (
    <>
      <PageHeader
        title="Geographic Intelligence"
        description="Served and excluded locations are read from the verified business profile. Excluded demand is reported here for visibility — it is never used to expand the service area."
        actions={<Button variant="primary" disabled={!can("editor")} loading={syncing} onClick={syncNow}>Sync now</Button>}
      />

      <Panel className="m-4">
        <PanelHeader title="Local SEO readiness" description="Deterministic name/address/contact consistency checks against this site's own verified profile and crawled pages — never external profile data." />
        {localSeoQuery.isLoading ? (
          <div className="p-4"><TableSkeleton rows={2} columns={4} /></div>
        ) : !assessment ? (
          <div className="p-4"><EmptyState title="Not assessed yet" description="Run a sync to compute local SEO readiness." /></div>
        ) : (
          <div className="grid grid-cols-2 gap-3 p-4 sm:grid-cols-4">
            {[
              ["Overall", assessment.overall_score],
              ["Name consistency", assessment.name_consistency_score],
              ["Address consistency", assessment.address_consistency_score],
              ["Contact consistency", assessment.contact_consistency_score],
            ].map(([label, value]) => (
              <div key={label as string} className="rounded-[6px] border border-line p-3 text-center">
                <p className="text-xl font-semibold text-ink">{value === null || value === undefined ? NO_DATA : value}</p>
                <p className="mt-1 text-xs text-ink-subtle">{label}</p>
              </div>
            ))}
            {assessment.issues.length > 0 ? (
              <div className="col-span-full">
                <p className="mb-1 text-xs font-medium text-ink-subtle">Issues</p>
                <div className="flex flex-wrap gap-1">
                  {assessment.issues.map((issue) => <Badge key={issue} tone="caution">{issue}</Badge>)}
                </div>
              </div>
            ) : null}
          </div>
        )}
      </Panel>

      <Panel className="m-4">
        <PanelHeader
          title="Business locations"
          actions={<Button size="sm" disabled={!can("editor")} onClick={() => setAddOpen(true)}>Add location</Button>}
        />
        {!locationsQuery.data || locationsQuery.data.length === 0 ? (
          <div className="p-4"><EmptyState title="No locations configured" description="Add a verified business location to enable local SEO consistency checks." /></div>
        ) : (
          <DataTable
            caption="Business locations"
            rows={locationsQuery.data}
            rowKey={(row) => row.id}
            columns={[
              { key: "name", header: "Name", render: (row) => <Cell>{row.name}</Cell> },
              { key: "city", header: "City", render: (row) => <Cell muted>{row.city}, {row.country}</Cell> },
              { key: "verified", header: "Verified", render: (row) => <Badge tone={row.verified ? "positive" : "neutral"}>{row.verified ? "Verified" : "Unverified"}</Badge> },
            ]}
          />
        )}
      </Panel>

      <Panel className="m-4">
        <PanelHeader title="Served locations" description="Backed by verified business profile data and observed search demand." />
        {served.length === 0 ? (
          <div className="p-4"><EmptyState title="No served-location demand observed yet" description="Run a sync after search data exists." /></div>
        ) : (
          <DataTable
            caption="Served locations"
            rows={served}
            rowKey={(row) => row.id}
            columns={[
              { key: "name", header: "Location", render: (row) => <Cell>{row.name}</Cell> },
              { key: "impressions", header: "Observed impressions", render: (row) => <Cell>{row.observed_impressions.toLocaleString()}</Cell> },
              { key: "page", header: "Has location page", render: (row) => <Badge tone={row.has_location_page ? "positive" : "caution"}>{row.has_location_page ? "Yes" : "No"}</Badge> },
            ]}
          />
        )}
      </Panel>

      <Panel className="m-4">
        <PanelHeader title="Excluded locations — demand reported, never a target" description="Real observed demand for a place this business does not serve. Reported for visibility only." />
        {excluded.length === 0 ? (
          <div className="p-4"><EmptyState title="No excluded-location demand observed" description="Nothing to report yet." /></div>
        ) : (
          <DataTable
            caption="Excluded locations"
            rows={excluded}
            rowKey={(row) => row.id}
            columns={[
              { key: "name", header: "Location", render: (row) => <Cell>{row.name}</Cell> },
              { key: "impressions", header: "Observed impressions (unsupported)", render: (row) => <Cell>{row.observed_impressions.toLocaleString()}</Cell> },
              { key: "excluded", header: "", render: () => <Badge tone="negative">Excluded market</Badge> },
            ]}
          />
        )}
      </Panel>

      {addOpen ? <AddLocationPanel siteId={siteId} onCreated={() => { setAddOpen(false); locationsQuery.mutate(); }} onClose={() => setAddOpen(false)} toast={toast} /> : null}
    </>
  );
}

function AddLocationPanel({ siteId, onCreated, onClose, toast }: {
  siteId: string;
  onCreated: () => void;
  onClose: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
}) {
  const [name, setName] = useState("");
  const [city, setCity] = useState("");
  const [country, setCountry] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (!name.trim() || !city.trim() || !country.trim()) {
      toast({ tone: "error", title: "Name, city and country are required." });
      return;
    }
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/geo/locations`, { name: name.trim(), city: city.trim(), country: country.trim() });
      toast({ tone: "success", title: "Location added." });
      onCreated();
    } catch (err) {
      toast({ tone: "error", title: "Could not add location", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel className="m-4">
      <PanelHeader title="Add business location" actions={<Button size="sm" onClick={onClose}>Close</Button>} />
      <div className="grid gap-4 p-4 sm:grid-cols-3">
        <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="City"><Input value={city} onChange={(e) => setCity(e.target.value)} /></Field>
        <Field label="Country"><Input value={country} onChange={(e) => setCountry(e.target.value)} /></Field>
      </div>
      <div className="flex justify-end gap-2 border-t border-line px-4 py-3">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={submit}>Add</Button>
      </div>
    </Panel>
  );
}
