"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Dialog } from "@/components/ui/overlay";
import { Badge, Button, Divider, Field, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher, waitForJob } from "@/lib/api";
import { formatDate, formatRelativeTime, humanise } from "@/lib/format";
import type { Health, IntegrationStatus } from "@/lib/types";

const PROVIDER_PLANNED = [
  { name: "Bing Webmaster Tools", note: "Planned. Not implemented in this batch." },
  { name: "Google Analytics 4", note: "Planned for conversion attribution in a later batch." },
  { name: "WordPress / Shopify connectors", note: "Planned for the publishing batch." },
];

export default function IntegrationsPage() {
  const { activeWorkspace, activeSite, sites, can, toast } = useApp();
  const [callbackStatus, setCallbackStatus] = useState<{ status: string; detail: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [selectOpen, setSelectOpen] = useState(false);
  const [syncProgress, setSyncProgress] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const status = params.get("google");
    if (status) {
      setCallbackStatus({ status, detail: params.get("detail") ?? "" });
      window.history.replaceState({}, "", window.location.pathname);
    }
  }, []);

  const key = activeWorkspace ? `/workspaces/${activeWorkspace.id}/integrations/google` : null;
  const { data, isLoading, mutate } = useSWR<IntegrationStatus>(key, fetcher, {
    revalidateOnFocus: false,
  });
  const healthQuery = useSWR<Health>("/health", fetcher, { revalidateOnFocus: false });

  async function connect() {
    if (!activeWorkspace) return;
    setBusy(true);
    setError(null);
    try {
      const response = await api.post<{ authorize_url: string }>(
        `/workspaces/${activeWorkspace.id}/integrations/google/authorize`,
      );
      window.location.href = response.authorize_url;
    } catch (caught) {
      setError(caught);
      setBusy(false);
    }
  }

  async function refreshProperties() {
    if (!activeWorkspace) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`/workspaces/${activeWorkspace.id}/integrations/google/refresh-properties`);
      await mutate();
      toast({ tone: "success", title: "Property list refreshed" });
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    if (!activeWorkspace) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`/workspaces/${activeWorkspace.id}/integrations/google/disconnect`);
      await mutate();
      toast({ tone: "success", title: "Disconnected", description: "The stored token was revoked." });
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function sync() {
    if (!activeSite) return;
    setBusy(true);
    setError(null);
    setSyncProgress("Queued");
    try {
      const response = await api.post<{ job_id: string }>(`/sites/${activeSite.id}/search/sync`, {});
      const outcome = await waitForJob(response.job_id, (job) =>
        setSyncProgress(job.progress_message ?? job.status),
      );
      if (outcome.status === "succeeded") {
        toast({
          tone: "success",
          title: "Sync finished",
          description: `${outcome.result.dates_processed ?? 0} day(s) ingested`,
        });
      } else {
        toast({ tone: "error", title: `Sync ${outcome.status}`, description: outcome.error ?? undefined });
      }
      await mutate();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
      setSyncProgress(null);
    }
  }

  const connected = data?.status === "connected";

  return (
    <>
      <PageHeader
        title="Integrations"
        description="Connect the data sources RankSEO reads from. Nothing is written to any external service, and the only Google scope requested is read-only Search Console access."
      />

      {callbackStatus ? (
        <Notice
          tone={
            callbackStatus.status === "connected"
              ? "success"
              : callbackStatus.status === "denied"
                ? "warning"
                : "danger"
          }
          className="mb-4"
          title={
            callbackStatus.status === "connected"
              ? "Google Search Console connected"
              : callbackStatus.status === "denied"
                ? "Connection cancelled"
                : "Connection failed"
          }
          onDismiss={() => setCallbackStatus(null)}
        >
          {callbackStatus.detail || "No further detail was returned."}
        </Notice>
      ) : null}

      {error ? (
        <div className="mb-4">
          <InlineError error={error} />
        </div>
      ) : null}
      {syncProgress ? (
        <Notice tone="info" className="mb-4" title="Sync running">
          {syncProgress}
        </Notice>
      ) : null}

      <Panel className="mb-4">
        <PanelHeader
          title="Google Search Console"
          description="Read-only access to your own search performance data"
          actions={
            isLoading ? null : !data?.configured ? (
              <Badge tone="caution">Not configured on this server</Badge>
            ) : connected ? (
              <>
                <Button onClick={refreshProperties} loading={busy} disabled={!can("owner")}>
                  Refresh properties
                </Button>
                <Button variant="danger" onClick={disconnect} loading={busy} disabled={!can("owner")}>
                  Disconnect
                </Button>
              </>
            ) : (
              <Button variant="primary" onClick={connect} loading={busy} disabled={!can("owner")}>
                Connect Google
              </Button>
            )
          }
        />

        {isLoading ? (
          <TableSkeleton rows={3} columns={2} />
        ) : (
          <div className="flex flex-col gap-4 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <Badge
                tone={
                  connected
                    ? "positive"
                    : data?.status === "error" || data?.status === "revoked"
                      ? "negative"
                      : "neutral"
                }
              >
                {humanise(data?.status ?? "unknown")}
              </Badge>
              {data?.external_account ? (
                <span className="text-xs text-ink-muted">{data.external_account}</span>
              ) : null}
              {data?.connected_at ? (
                <span className="text-2xs text-ink-subtle">
                  Connected {formatRelativeTime(data.connected_at)}
                </span>
              ) : null}
              {data?.last_sync_at ? (
                <span className="text-2xs text-ink-subtle">
                  Last sync {formatRelativeTime(data.last_sync_at)}
                </span>
              ) : null}
            </div>

            {data?.last_error ? (
              <Notice tone="danger" title="Last error from Google">
                {data.last_error}
              </Notice>
            ) : null}

            {!data?.configured ? (
              <Notice tone="warning" title="Server configuration required">
                <p>{data?.setup_hint}</p>
                <ol className="mt-2 list-decimal space-y-1 pl-4">
                  <li>In Google Cloud Console, enable the Search Console API.</li>
                  <li>
                    Create an OAuth 2.0 client of type <strong>Web application</strong>.
                  </li>
                  <li>
                    Add this exact redirect URI:{" "}
                    <code className="font-mono break-all">
                      {typeof window === "undefined"
                        ? "/api/v1/integrations/google/callback"
                        : `${window.location.origin}/api/v1/integrations/google/callback`}
                    </code>
                  </li>
                  <li>
                    Set <code className="font-mono">RANKSEO_GOOGLE_CLIENT_ID</code>,{" "}
                    <code className="font-mono">RANKSEO_GOOGLE_CLIENT_SECRET</code> and{" "}
                    <code className="font-mono">RANKSEO_GOOGLE_REDIRECT_URI</code>, then restart the API.
                  </li>
                  <li>
                    Set <code className="font-mono">RANKSEO_TOKEN_ENCRYPTION_KEY</code> to a Fernet key so
                    refresh tokens are encrypted at rest.
                  </li>
                </ol>
                <p className="mt-2">
                  Until this is configured, use the CSV import on the Search Intelligence screen. RankSEO
                  will not claim a connection it does not have.
                </p>
              </Notice>
            ) : connected ? (
              <>
                <div>
                  <p className="text-2xs tracking-wide text-ink-subtle uppercase">Granted scopes</p>
                  <div className="mt-1 flex flex-wrap gap-1.5">
                    {data.scopes.map((scope) => (
                      <Badge key={scope} tone="accent">
                        {scope.replace("https://www.googleapis.com/auth/", "")}
                      </Badge>
                    ))}
                  </div>
                  <p className="mt-1.5 text-2xs text-ink-subtle">
                    Read-only. RankSEO cannot change anything in your Search Console account.
                  </p>
                </div>

                <Divider />

                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-2xs tracking-wide text-ink-subtle uppercase">
                      Properties you can read ({data.available_properties.length})
                    </p>
                    <Button size="sm" onClick={() => setSelectOpen(true)} disabled={!can("editor")}>
                      Attach a property to a website
                    </Button>
                  </div>
                  {data.available_properties.length === 0 ? (
                    <p className="mt-1.5 text-xs text-ink-muted">
                      The connected account holds no verified Search Console property.
                    </p>
                  ) : (
                    <ul className="mt-1.5 flex flex-wrap gap-1.5">
                      {data.available_properties.map((property) => (
                        <li key={property}>
                          <Badge tone="neutral">{property}</Badge>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </>
            ) : (
              <Notice tone="info">
                Google OAuth is configured on this server. Connecting requests only the read-only
                Search Console scope, binds the OAuth state to your session, and uses PKCE. The refresh
                token is encrypted before it is stored and is never returned to the browser.
              </Notice>
            )}
          </div>
        )}
      </Panel>

      <Panel className="mb-4">
        <PanelHeader
          title="Per-website data coverage"
          description="What each website has, and from which source"
          actions={
            <Button
              onClick={sync}
              loading={busy}
              disabled={!connected || !can("editor") || !activeSite?.gsc_property_id}
              title={
                !connected
                  ? "Connect Google Search Console first"
                  : !activeSite?.gsc_property_id
                    ? "Attach a Search Console property to this website first"
                    : undefined
              }
            >
              Sync {activeSite?.name ?? "website"}
            </Button>
          }
        />
        {isLoading ? (
          <TableSkeleton rows={3} columns={4} />
        ) : (data?.coverage ?? []).length === 0 ? (
          <EmptyState title="No websites registered" description="Add a website to see its coverage." />
        ) : (
          <DataTable
            caption="Per-website data coverage"
            rows={data?.coverage ?? []}
            rowKey={(row) => row.site_id}
            columns={[
              { key: "site", header: "Website", render: (row) => <Cell>{row.site_name}</Cell> },
              {
                key: "property",
                header: "Search Console property",
                render: (row) =>
                  row.gsc_property_id ? (
                    <Cell mono muted>
                      {row.gsc_property_id}
                    </Cell>
                  ) : (
                    <Badge tone="caution">Not attached</Badge>
                  ),
              },
              {
                key: "api",
                header: "API data",
                render: (row) => {
                  const entry = row.sources.find((source) => source.source === "gsc_api");
                  return entry?.has_data ? (
                    <Cell muted>
                      {formatDate(entry.earliest_date)} – {formatDate(entry.latest_date)}
                    </Cell>
                  ) : (
                    <Badge tone="neutral">None</Badge>
                  );
                },
              },
              {
                key: "csv",
                header: "CSV data",
                hideOnMobile: true,
                render: (row) => {
                  const entry = row.sources.find((source) => source.source === "gsc_csv");
                  return entry?.has_data ? (
                    <Cell muted>
                      {formatDate(entry.earliest_date)} – {formatDate(entry.latest_date)}
                    </Cell>
                  ) : (
                    <Badge tone="neutral">None</Badge>
                  );
                },
              },
            ]}
          />
        )}
      </Panel>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Panel>
          <PanelHeader title="Planned integrations" description="Listed for transparency, not built yet" />
          <ul className="divide-y divide-line">
            {PROVIDER_PLANNED.map((provider) => (
              <li key={provider.name} className="flex items-start justify-between gap-3 px-4 py-3">
                <div>
                  <p className="text-xs font-medium text-ink">{provider.name}</p>
                  <p className="mt-0.5 text-2xs text-ink-subtle">{provider.note}</p>
                </div>
                <Badge tone="neutral">Planned</Badge>
              </li>
            ))}
          </ul>
        </Panel>

        <Panel>
          <PanelHeader title="Server status" description="Read from the API's health endpoint" />
          {healthQuery.isLoading ? (
            <TableSkeleton rows={4} columns={2} />
          ) : (
            <dl className="divide-y divide-line">
              {[
                ["API", healthQuery.data?.status ?? "unknown"],
                ["Version", healthQuery.data?.version ?? "unknown"],
                ["Environment", healthQuery.data?.environment ?? "unknown"],
                ["Database", healthQuery.data?.database ?? "unknown"],
                [
                  "Migrations applied",
                  healthQuery.data?.migrations_applied === null
                    ? "unknown"
                    : healthQuery.data?.migrations_applied
                      ? "yes"
                      : "no",
                ],
                [
                  "Google OAuth configured",
                  healthQuery.data?.checks?.google_oauth_configured ? "yes" : "no",
                ],
                [
                  "Token encryption key set",
                  healthQuery.data?.checks?.token_encryption_configured
                    ? "yes"
                    : "derived from secret key (development only)",
                ],
                [
                  "Jobs queued or running",
                  Object.entries(healthQuery.data?.worker_queue ?? {})
                    .map(([status, count]) => `${count} ${status}`)
                    .join(", ") || "none",
                ],
              ].map(([label, value]) => (
                <div key={String(label)} className="flex items-baseline justify-between gap-3 px-4 py-2.5">
                  <dt className="text-xs text-ink-muted">{label}</dt>
                  <dd className="text-xs text-ink">{String(value)}</dd>
                </div>
              ))}
            </dl>
          )}
        </Panel>
      </div>

      <SelectPropertyDialog
        open={selectOpen}
        onClose={() => setSelectOpen(false)}
        properties={data?.available_properties ?? []}
        sites={sites.filter((site) => site.workspace_id === activeWorkspace?.id)}
        workspaceId={activeWorkspace?.id ?? ""}
        onAttached={async () => {
          setSelectOpen(false);
          await mutate();
          toast({ tone: "success", title: "Property attached" });
        }}
      />
    </>
  );
}

function SelectPropertyDialog({
  open,
  onClose,
  properties,
  sites,
  workspaceId,
  onAttached,
}: {
  open: boolean;
  onClose: () => void;
  properties: string[];
  sites: { id: string; name: string }[];
  workspaceId: string;
  onAttached: () => void;
}) {
  const [siteId, setSiteId] = useState(sites[0]?.id ?? "");
  const [propertyId, setPropertyId] = useState(properties[0] ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function attach() {
    setBusy(true);
    setError(null);
    try {
      await api.post(`/workspaces/${workspaceId}/integrations/google/select-property`, {
        site_id: siteId,
        property_id: propertyId,
      });
      onAttached();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Attach a Search Console property"
      description="Data is stored against the exact property it came from, so page URLs and totals always reconcile."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            onClick={attach}
            loading={busy}
            disabled={!siteId || !propertyId}
          >
            Attach property
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Website" htmlFor="attach-site" required>
          <Select id="attach-site" value={siteId} onChange={(event) => setSiteId(event.target.value)}>
            {sites.map((site) => (
              <option key={site.id} value={site.id}>
                {site.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="Search Console property"
          htmlFor="attach-property"
          required
          hint="Only properties the connected account can read are listed."
        >
          <Select
            id="attach-property"
            value={propertyId}
            onChange={(event) => setPropertyId(event.target.value)}
          >
            {properties.map((property) => (
              <option key={property} value={property}>
                {property}
              </option>
            ))}
          </Select>
        </Field>
        {error ? <InlineError error={error} /> : null}
      </div>
    </Dialog>
  );
}
