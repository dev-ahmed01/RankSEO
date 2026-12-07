"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Divider, Field, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { ApiError, api, buildQuery, fetcher } from "@/lib/api";
import { formatRelativeTime, humanise, NO_DATA, pathOf } from "@/lib/format";
import type { ToastMessage } from "@/components/ui/overlay";
import type {
  ConnectorCredential,
  ConnectorCredentialCreated,
  ConnectorInstallation,
  DeploymentEvent,
  MetadataVersion,
  Paginated,
  PublishingPolicy,
} from "@/lib/types";

const LIMIT = 50;
type Tab = "overview" | "connector" | "policy" | "versions" | "events";
type ToastFn = (toast: Omit<ToastMessage, "id">) => void;

export default function PublishingPage() {
  const { activeSite, can, toast } = useApp();
  const [tab, setTab] = useState<Tab>("overview");

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Publishing" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to manage its connector and publishing." />
      </>
    );
  }

  const installationKey = `/sites/${activeSite.id}/connector`;
  const installation = useSWR<ConnectorInstallation>(installationKey, (p: string) => fetcher<ConnectorInstallation>(p), {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  const notInstalled = installation.error instanceof ApiError && installation.error.status === 404;

  return (
    <>
      <PageHeader
        title="Publishing"
        description="Review what has actually been applied to your live website, and roll anything back."
      />
      <div className="flex gap-1 border-b border-line px-1">
        {(
          [
            ["overview", "Overview"],
            ["connector", "Connector"],
            ["policy", "Policy"],
            ["versions", "Version history"],
            ["events", "Activity"],
          ] as [Tab, string][]
        ).map(([value, label]) => (
          <button
            key={value}
            type="button"
            onClick={() => setTab(value)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
              tab === value ? "border-accent text-ink" : "border-transparent text-ink-muted hover:text-ink"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {notInstalled ? (
        <InstallPanel siteId={activeSite.id} canEdit={can("owner")} onInstalled={() => installation.mutate()} />
      ) : installation.error ? (
        <ErrorState error={installation.error} onRetry={() => installation.mutate()} />
      ) : !installation.data ? (
        <TableSkeleton rows={4} columns={1} />
      ) : (
        <>
          {tab === "overview" && <OverviewTab siteId={activeSite.id} installation={installation.data} />}
          {tab === "connector" && (
            <ConnectorTab siteId={activeSite.id} installation={installation.data} canEdit={can("owner")} refresh={() => installation.mutate()} toast={toast} />
          )}
          {tab === "policy" && <PolicyTab siteId={activeSite.id} canEdit={can("editor")} toast={toast} />}
          {tab === "versions" && <VersionsTab siteId={activeSite.id} canEdit={can("editor")} toast={toast} />}
          {tab === "events" && <EventsTab siteId={activeSite.id} />}
        </>
      )}
    </>
  );
}

function InstallPanel({ siteId, canEdit, onInstalled }: { siteId: string; canEdit: boolean; onInstalled: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function install() {
    setBusy(true);
    setError(null);
    try {
      await api.post(`/sites/${siteId}/connector/install`, { framework: "nextjs" });
      onInstalled();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel className="mt-4">
      <EmptyState
        title="No connector installed yet"
        description="Install a connector to let RankSEO publish approved metadata changes to this website — nothing is published until you also create a credential and enable publishing."
        action={
          canEdit ? (
            <Button variant="primary" loading={busy} onClick={install}>
              Install connector
            </Button>
          ) : (
            <p className="text-xs text-ink-subtle">Only a workspace owner can install a connector.</p>
          )
        }
      />
      {error ? <div className="px-4 pb-4"><InlineError error={error} /></div> : null}
    </Panel>
  );
}

function OverviewTab({ siteId, installation }: { siteId: string; installation: ConnectorInstallation }) {
  const policyQuery = useSWR<PublishingPolicy>(`/sites/${siteId}/publishing/policy`, (p: string) => fetcher<PublishingPolicy>(p));
  const versionsQuery = useSWR<Paginated<MetadataVersion>>(
    `/sites/${siteId}/publishing/versions${buildQuery({ limit: 5 })}`,
    (p: string) => fetcher<Paginated<MetadataVersion>>(p),
  );

  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-3">
      <Panel>
        <PanelHeader title="Connector status" />
        <div className="space-y-2 px-4 py-3 text-sm">
          <Row label="Status">
            <Badge tone={installation.status === "connected" ? "positive" : installation.status === "disabled" ? "negative" : "neutral"}>
              {humanise(installation.status)}
            </Badge>
          </Row>
          <Row label="Framework">{humanise(installation.framework)}</Row>
          <Row label="Publishing enabled">{installation.publishing_enabled ? "Yes" : "No"}</Row>
          <Row label="Current manifest version">{installation.current_manifest_version}</Row>
          <Row label="Last heartbeat">{installation.last_heartbeat_at ? formatRelativeTime(installation.last_heartbeat_at) : NO_DATA}</Row>
          <Row label="Last manifest fetch">{installation.last_sync_at ? formatRelativeTime(installation.last_sync_at) : NO_DATA}</Row>
        </div>
      </Panel>
      <Panel>
        <PanelHeader title="Publishing policy" />
        <div className="space-y-2 px-4 py-3 text-sm">
          {policyQuery.data ? (
            <>
              <Row label="Mode">
                <Badge tone={policyQuery.data.mode === "monitor_only" ? "neutral" : policyQuery.data.mode === "approval_required" ? "accent" : "caution"}>
                  {humanise(policyQuery.data.mode)}
                </Badge>
              </Row>
              <Row label="Minimum quality score">{policyQuery.data.min_quality_score}</Row>
              <Row label="Max changes / {policyQuery.data.period_days}d">{policyQuery.data.max_changes_per_period}</Row>
              <Row label="Min interval per page">{policyQuery.data.min_interval_days_between_changes} days</Row>
              <Row label="Emergency freeze">
                {policyQuery.data.emergency_freeze ? <Badge tone="negative">Frozen</Badge> : "No"}
              </Row>
            </>
          ) : (
            <p className="text-xs text-ink-subtle">Loading…</p>
          )}
        </div>
      </Panel>
      <Panel>
        <PanelHeader title="Recent versions" />
        {versionsQuery.data && versionsQuery.data.items.length > 0 ? (
          <ul className="divide-y divide-line text-sm">
            {versionsQuery.data.items.map((version) => (
              <li key={version.id} className="px-4 py-2.5">
                <p className="truncate font-medium text-ink">{pathOf(version.page_url)}</p>
                <p className="mt-0.5 truncate text-xs text-ink-muted">{version.published_title}</p>
                <p className="mt-0.5 text-2xs text-ink-subtle">
                  v{version.version_number} · {humanise(version.state)} · {version.deployed_at ? formatRelativeTime(version.deployed_at) : NO_DATA}
                </p>
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-4 py-6 text-center text-xs text-ink-subtle">Nothing has been published yet.</p>
        )}
      </Panel>
    </div>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-ink-muted">{label}</span>
      <span className="text-right font-medium text-ink">{children}</span>
    </div>
  );
}

function ConnectorTab({
  siteId, installation, canEdit, refresh, toast,
}: {
  siteId: string;
  installation: ConnectorInstallation;
  canEdit: boolean;
  refresh: () => void;
  toast: ToastFn;
}) {
  const credentialsQuery = useSWR<ConnectorCredential[]>(`/sites/${siteId}/connector/credentials`, (p: string) => fetcher<ConnectorCredential[]>(p));
  const [newToken, setNewToken] = useState<ConnectorCredentialCreated | null>(null);
  const [label, setLabel] = useState("Production");
  const [scopes, setScopes] = useState<string[]>(["manifest_read"]);
  const [busy, setBusy] = useState(false);

  async function createCredential() {
    setBusy(true);
    try {
      const created = await api.post<ConnectorCredentialCreated>(`/sites/${siteId}/connector/credentials`, { label, scopes });
      setNewToken(created);
      credentialsQuery.mutate();
    } catch (err) {
      toast({ tone: "error", title: "Could not create credential", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: string) {
    await api.post(`/sites/${siteId}/connector/credentials/${id}/revoke`, {});
    credentialsQuery.mutate();
  }

  async function act(action: "enable" | "disable" | "rotate-key") {
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/connector/${action}`, {});
      toast({ tone: "success", title: `Connector ${action === "rotate-key" ? "key rotated" : action + "d"}.` });
      refresh();
    } catch (err) {
      toast({ tone: "error", title: "Action failed", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-4 space-y-4">
      <Panel>
        <PanelHeader
          title="Signing key"
          description="This public key is what your connector verifies every manifest against. Copy it into your site's own configuration — never fetch it at runtime."
          actions={
            canEdit ? (
              <Button size="sm" loading={busy} onClick={() => act("rotate-key")}>
                Rotate key
              </Button>
            ) : null
          }
        />
        <div className="px-4 py-3">
          <code className="block overflow-x-auto rounded-[5px] bg-surface-sunken px-2.5 py-2 text-xs">{installation.signing_public_key}</code>
        </div>
      </Panel>

      <Panel>
        <PanelHeader
          title="Publishing enabled"
          description="A second, independent switch required before policy-based automation can ever publish without a human click."
          actions={
            canEdit ? (
              <Button size="sm" loading={busy} onClick={() => act(installation.publishing_enabled ? "disable" : "enable")}>
                {installation.publishing_enabled ? "Disable connector" : "Enable publishing"}
              </Button>
            ) : null
          }
        />
      </Panel>

      <Panel>
        <PanelHeader
          title="Credentials"
          description="Scoped bearer tokens the connector uses to authenticate. The token is shown once, at creation."
        />
        {newToken ? (
          <Notice tone="success" title="Copy this token now — it will not be shown again" onDismiss={() => setNewToken(null)}>
            <code className="mt-1 block overflow-x-auto rounded-[5px] bg-surface-sunken px-2.5 py-2 text-xs">{newToken.token}</code>
          </Notice>
        ) : null}
        {canEdit ? (
          <div className="flex flex-wrap items-end gap-2 border-b border-line px-4 py-3">
            <Field label="Label">
              <Input value={label} onChange={(e) => setLabel(e.target.value)} className="w-40" />
            </Field>
            <Field label="Scopes">
              <Select multiple value={scopes} onChange={(e) => setScopes(Array.from(e.target.selectedOptions).map((o) => o.value))} className="h-16 w-48">
                <option value="manifest_read">manifest_read</option>
                <option value="heartbeat_write">heartbeat_write</option>
                <option value="ack_write">ack_write</option>
              </Select>
            </Field>
            <Button size="sm" variant="primary" loading={busy} onClick={createCredential}>
              Create credential
            </Button>
          </div>
        ) : null}
        <ul className="divide-y divide-line">
          {(credentialsQuery.data ?? []).map((cred) => (
            <li key={cred.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm">
              <div>
                <p className="font-medium text-ink">{cred.label}</p>
                <p className="text-xs text-ink-subtle">
                  {cred.token_prefix}… · {cred.scopes.join(", ")} · created {formatRelativeTime(cred.created_at)}
                </p>
              </div>
              {cred.revoked_at ? (
                <Badge tone="negative">Revoked</Badge>
              ) : canEdit ? (
                <Button size="sm" onClick={() => revoke(cred.id)}>
                  Revoke
                </Button>
              ) : null}
            </li>
          ))}
          {(credentialsQuery.data ?? []).length === 0 ? (
            <li className="px-4 py-6 text-center text-xs text-ink-subtle">No credentials yet.</li>
          ) : null}
        </ul>
      </Panel>
    </div>
  );
}

function PolicyTab({ siteId, canEdit, toast }: { siteId: string; canEdit: boolean; toast: ToastFn }) {
  const query = useSWR<PublishingPolicy>(`/sites/${siteId}/publishing/policy`, (p: string) => fetcher<PublishingPolicy>(p));
  const [draft, setDraft] = useState<PublishingPolicy | null>(null);
  const policy = draft ?? query.data ?? null;
  const [busy, setBusy] = useState(false);

  if (!policy) return <TableSkeleton rows={6} columns={1} />;

  async function save() {
    setBusy(true);
    try {
      const updated = await api.put<PublishingPolicy>(`/sites/${siteId}/publishing/policy`, policy);
      setDraft(null);
      query.mutate(updated);
      toast({ tone: "success", title: "Publishing policy updated." });
    } catch (err) {
      toast({ tone: "error", title: "Could not save policy", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel className="mt-4">
      <PanelHeader
        title="Deployment policy"
        description="Monitor Only never publishes anything, regardless of any other setting below."
        actions={
          canEdit ? (
            <Button variant="primary" size="sm" loading={busy} onClick={save}>
              Save
            </Button>
          ) : null
        }
      />
      <div className="grid gap-4 p-4 sm:grid-cols-2">
        <Field label="Mode">
          <Select
            disabled={!canEdit}
            value={policy.mode}
            onChange={(e) => setDraft({ ...policy, mode: e.target.value as PublishingPolicy["mode"] })}
          >
            <option value="monitor_only">Monitor Only (never publishes)</option>
            <option value="approval_required">Approval Required</option>
            <option value="policy_based_automation">Policy-Based Automation</option>
          </Select>
        </Field>
        <Field label="Minimum quality score">
          <Input
            disabled={!canEdit}
            type="number"
            min={0}
            max={100}
            value={policy.min_quality_score}
            onChange={(e) => setDraft({ ...policy, min_quality_score: Number(e.target.value) })}
          />
        </Field>
        <Field label="Minimum evidence confidence">
          <Select
            disabled={!canEdit}
            value={policy.min_evidence_confidence}
            onChange={(e) => setDraft({ ...policy, min_evidence_confidence: e.target.value as PublishingPolicy["min_evidence_confidence"] })}
          >
            <option value="low">Low</option>
            <option value="medium">Medium</option>
            <option value="high">High</option>
          </Select>
        </Field>
        <Field label="Max changes per period">
          <Input
            disabled={!canEdit}
            type="number"
            min={1}
            value={policy.max_changes_per_period}
            onChange={(e) => setDraft({ ...policy, max_changes_per_period: Number(e.target.value) })}
          />
        </Field>
        <Field label="Period (days)">
          <Input
            disabled={!canEdit}
            type="number"
            min={1}
            value={policy.period_days}
            onChange={(e) => setDraft({ ...policy, period_days: Number(e.target.value) })}
          />
        </Field>
        <Field label="Minimum interval between changes to the same page (days)">
          <Input
            disabled={!canEdit}
            type="number"
            min={0}
            value={policy.min_interval_days_between_changes}
            onChange={(e) => setDraft({ ...policy, min_interval_days_between_changes: Number(e.target.value) })}
          />
        </Field>
      </div>
      <Divider />
      <div className="px-4 py-3">
        <p className="text-xs font-medium text-ink-muted">Protected path patterns (never published to)</p>
        <p className="mt-1 font-mono text-xs text-ink-subtle">{policy.protected_path_patterns.join(", ")}</p>
      </div>
    </Panel>
  );
}

function VersionsTab({ siteId, canEdit, toast }: { siteId: string; canEdit: boolean; toast: ToastFn }) {
  const [offset, setOffset] = useState(0);
  const query = useSWR<Paginated<MetadataVersion>>(
    `/sites/${siteId}/publishing/versions${buildQuery({ limit: LIMIT, offset })}`,
    (p: string) => fetcher<Paginated<MetadataVersion>>(p),
  );

  async function rollback(pageId: string) {
    if (!window.confirm("Roll back this page's published metadata? This restores the previous version, or the site's native metadata if there is none.")) return;
    try {
      await api.post(`/sites/${siteId}/publishing/rollback`, { page_id: pageId, reason: "Manual rollback from the dashboard" });
      toast({ tone: "success", title: "Rolled back." });
      query.mutate();
    } catch (err) {
      toast({ tone: "error", title: "Rollback failed", description: err instanceof Error ? err.message : undefined });
    }
  }

  async function verify(versionId: string) {
    try {
      const result = await api.post<{ passed: boolean }>(`/sites/${siteId}/publishing/versions/${versionId}/verify`, {});
      toast({
        tone: result.passed ? "success" : "error",
        title: result.passed ? "Verified: the live page matches." : "Verification found a mismatch — see version history.",
      });
      query.mutate();
    } catch (err) {
      toast({ tone: "error", title: "Verification failed", description: err instanceof Error ? err.message : undefined });
    }
  }

  if (query.isLoading) return <TableSkeleton rows={8} columns={5} />;
  if (query.error) return <ErrorState error={query.error} onRetry={() => query.mutate()} />;
  if (!query.data || query.data.items.length === 0) {
    return <EmptyState title="Nothing published yet" description="Approved recommendations you publish will appear here with their full version history." />;
  }

  return (
    <Panel className="mt-4">
      <DataTable
        caption="Published metadata versions"
        rows={query.data.items}
        rowKey={(row) => row.id}
        columns={[
          { key: "page", header: "Page", render: (row) => <Cell title={row.page_url}>{pathOf(row.page_url)}</Cell> },
          { key: "title", header: "Published title", render: (row) => <Cell muted>{row.published_title}</Cell>, hideOnMobile: true },
          { key: "version", header: "Version", render: (row) => <Cell mono>v{row.version_number}</Cell> },
          {
            key: "state",
            header: "State",
            render: (row) => (
              <Badge tone={row.state === "verified" ? "positive" : row.state === "rolled_back" ? "negative" : "accent"}>
                {humanise(row.state)}
              </Badge>
            ),
          },
          { key: "deployed_at", header: "Deployed", render: (row) => <Cell muted>{row.deployed_at ? formatRelativeTime(row.deployed_at) : NO_DATA}</Cell> },
          {
            key: "actions",
            header: "",
            render: (row) =>
              canEdit && row.state !== "rolled_back" ? (
                <div className="flex gap-1.5">
                  <Button size="sm" onClick={() => verify(row.id)}>
                    Verify
                  </Button>
                  <Button size="sm" onClick={() => rollback(row.page_id)}>
                    Roll back
                  </Button>
                </div>
              ) : null,
          },
        ]}
      />
      <Pagination total={query.data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="versions" />
    </Panel>
  );
}

function EventsTab({ siteId }: { siteId: string }) {
  const [offset, setOffset] = useState(0);
  const query = useSWR<Paginated<DeploymentEvent>>(
    `/sites/${siteId}/publishing/events${buildQuery({ limit: LIMIT, offset })}`,
    (p: string) => fetcher<Paginated<DeploymentEvent>>(p),
  );

  if (query.isLoading) return <TableSkeleton rows={8} columns={3} />;
  if (query.error) return <ErrorState error={query.error} onRetry={() => query.mutate()} />;
  if (!query.data || query.data.items.length === 0) {
    return <EmptyState title="No connector activity yet" description="Manifest fetches, heartbeats, and acknowledgements from your connector will appear here." />;
  }

  return (
    <Panel className="mt-4">
      <DataTable
        caption="Connector activity"
        rows={query.data.items}
        rowKey={(row) => row.id}
        columns={[
          { key: "event", header: "Event", render: (row) => <Cell>{humanise(row.event_type)}</Cell> },
          { key: "version", header: "Manifest version", render: (row) => <Cell mono>{row.version_number ?? NO_DATA}</Cell> },
          { key: "when", header: "When", render: (row) => <Cell muted>{formatRelativeTime(row.created_at)}</Cell> },
        ]}
      />
      <Pagination total={query.data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="events" />
    </Panel>
  );
}
