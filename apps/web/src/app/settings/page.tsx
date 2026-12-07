"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Dialog } from "@/components/ui/overlay";
import {
  Badge,
  Button,
  Divider,
  Field,
  Input,
  Panel,
  PanelHeader,
  Select,
} from "@/components/ui/primitives";
import { EmptyState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher } from "@/lib/api";
import { formatDate, formatRelativeTime, humanise } from "@/lib/format";
import type { Membership, Role, ScoringSettings } from "@/lib/types";

export default function SettingsPage() {
  const { activeWorkspace, activeSite, session, can, toast, refreshSession } = useApp();
  const [inviteOpen, setInviteOpen] = useState(false);
  const [generatedPassword, setGeneratedPassword] = useState<{ email: string; password: string } | null>(
    null,
  );

  const membersKey = activeWorkspace ? `/workspaces/${activeWorkspace.id}/members` : null;
  const membersQuery = useSWR<Membership[]>(membersKey, fetcher, { revalidateOnFocus: false });

  const scoringKey = activeSite ? `/sites/${activeSite.id}/scoring-settings` : null;
  const scoringQuery = useSWR<ScoringSettings>(scoringKey, fetcher, { revalidateOnFocus: false });

  async function changeRole(membership: Membership, role: Role) {
    if (!activeWorkspace) return;
    try {
      await api.patch(`/workspaces/${activeWorkspace.id}/members/${membership.id}`, { role });
      await Promise.all([membersQuery.mutate(), refreshSession()]);
      toast({ tone: "success", title: `${membership.user_email} is now ${role}` });
    } catch (caught) {
      toast({
        tone: "error",
        title: "Could not change the role",
        description: caught instanceof Error ? caught.message : undefined,
      });
    }
  }

  async function removeMember(membership: Membership) {
    if (!activeWorkspace) return;
    try {
      await api.del(`/workspaces/${activeWorkspace.id}/members/${membership.id}`);
      await Promise.all([membersQuery.mutate(), refreshSession()]);
      toast({ tone: "success", title: "Member removed", description: "Their sessions were revoked." });
    } catch (caught) {
      toast({
        tone: "error",
        title: "Could not remove the member",
        description: caught instanceof Error ? caught.message : undefined,
      });
    }
  }

  return (
    <>
      <PageHeader
        title="Settings"
        description="Account, workspace members, roles and the scoring configuration used by the intelligence engine."
      />

      <div className="flex flex-col gap-4">
        <AccountPanel />

        <Panel>
          <PanelHeader
            title="Workspace members"
            description={
              activeWorkspace
                ? `${activeWorkspace.name} · your role: ${activeWorkspace.role}`
                : undefined
            }
            actions={
              <Button
                variant="primary"
                onClick={() => setInviteOpen(true)}
                disabled={!can("owner")}
                title={can("owner") ? undefined : "Only an owner can add members"}
              >
                Add member
              </Button>
            }
          />
          {membersQuery.isLoading ? (
            <TableSkeleton rows={3} columns={4} />
          ) : (
            <>
              <DataTable
                caption="Workspace members"
                rows={membersQuery.data ?? []}
                rowKey={(member) => member.id}
                columns={[
                  {
                    key: "person",
                    header: "Person",
                    render: (member) => (
                      <div className="min-w-0">
                        <span className="block truncate text-ink">
                          {member.user_name ?? member.user_email}
                        </span>
                        <span className="block truncate text-2xs text-ink-subtle">
                          {member.user_email}
                          {member.user_id === session?.user.id ? " (you)" : ""}
                        </span>
                      </div>
                    ),
                  },
                  {
                    key: "role",
                    header: "Role",
                    render: (member) =>
                      can("owner") ? (
                        <>
                          <label className="sr-only" htmlFor={`role-${member.id}`}>
                            Role for {member.user_email}
                          </label>
                          <Select
                            id={`role-${member.id}`}
                            value={member.role}
                            onChange={(event) => changeRole(member, event.target.value as Role)}
                            className="w-28"
                          >
                            <option value="owner">Owner</option>
                            <option value="editor">Editor</option>
                            <option value="viewer">Viewer</option>
                          </Select>
                        </>
                      ) : (
                        <Badge tone="neutral">{humanise(member.role)}</Badge>
                      ),
                  },
                  {
                    key: "added",
                    header: "Added",
                    hideOnMobile: true,
                    render: (member) => <Cell muted>{formatRelativeTime(member.created_at)}</Cell>,
                  },
                  {
                    key: "actions",
                    header: "",
                    align: "right",
                    srHeader: "Actions",
                    render: (member) => (
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() => removeMember(member)}
                        disabled={!can("owner")}
                      >
                        Remove
                      </Button>
                    ),
                  },
                ]}
              />
              <div className="border-t border-line px-4 py-3">
                <dl className="grid grid-cols-1 gap-3 text-2xs text-ink-muted sm:grid-cols-3">
                  <div>
                    <dt className="font-medium text-ink">Owner</dt>
                    <dd>Everything, plus members, credentials and site authorisation.</dd>
                  </div>
                  <div>
                    <dt className="font-medium text-ink">Editor</dt>
                    <dd>Manages authorised site data: crawls, imports, reviews, profiles.</dd>
                  </div>
                  <div>
                    <dt className="font-medium text-ink">Viewer</dt>
                    <dd>Read-only across every screen.</dd>
                  </div>
                </dl>
              </div>
            </>
          )}
        </Panel>

        <Panel>
          <PanelHeader
            title="Scoring configuration"
            description={
              activeSite
                ? `Weights and thresholds used when scoring ${activeSite.name}`
                : "Select a website to configure scoring"
            }
          />
          {!activeSite ? (
            <EmptyState title="No website selected" />
          ) : scoringQuery.isLoading ? (
            <TableSkeleton rows={5} columns={2} />
          ) : scoringQuery.data ? (
            <ScoringForm
              siteId={activeSite.id}
              settings={scoringQuery.data}
              canEdit={can("editor")}
              onSaved={async () => {
                await scoringQuery.mutate();
                toast({ tone: "success", title: "Scoring settings saved" });
              }}
            />
          ) : null}
        </Panel>

        <DataRetentionPanel />
      </div>

      <InviteDialog
        open={inviteOpen}
        workspaceId={activeWorkspace?.id ?? ""}
        onClose={() => setInviteOpen(false)}
        onInvited={async (member) => {
          setInviteOpen(false);
          await membersQuery.mutate();
          if (member.initial_password) {
            setGeneratedPassword({
              email: member.user_email ?? "",
              password: member.initial_password,
            });
          } else {
            toast({ tone: "success", title: "Member added" });
          }
        }}
      />

      <Dialog
        open={Boolean(generatedPassword)}
        onClose={() => setGeneratedPassword(null)}
        title="Share this password once"
        description="RankSEO generated an initial password. It is shown here only once and is stored only as an Argon2id hash."
        footer={<Button variant="primary" onClick={() => setGeneratedPassword(null)}>Done</Button>}
      >
        <div className="flex flex-col gap-2">
          <p className="text-xs text-ink-muted">{generatedPassword?.email}</p>
          <code className="rounded-[5px] border border-line bg-surface-sunken px-2.5 py-2 font-mono text-sm break-all text-ink">
            {generatedPassword?.password}
          </code>
          <Notice tone="warning">
            Send it over a channel you trust and ask them to change it after signing in. It cannot be
            retrieved again.
          </Notice>
        </div>
      </Dialog>
    </>
  );
}

function AccountPanel() {
  const { session, toast } = useApp();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function changePassword() {
    setBusy(true);
    setError(null);
    try {
      await api.post("/auth/change-password", { current_password: current, new_password: next });
      toast({
        tone: "success",
        title: "Password changed",
        description: "All sessions were revoked; sign in again.",
      });
      window.location.href = "/sign-in";
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function revokeAll() {
    try {
      await api.post("/auth/logout-all");
      window.location.href = "/sign-in";
    } catch (caught) {
      setError(caught);
    }
  }

  return (
    <Panel>
      <PanelHeader title="Your account" description={session?.user.email} />
      <div className="flex flex-col gap-4 p-4">
        <dl className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div>
            <dt className="text-2xs text-ink-subtle">Name</dt>
            <dd className="text-xs text-ink">{session?.user.full_name ?? "Not set"}</dd>
          </div>
          <div>
            <dt className="text-2xs text-ink-subtle">Last sign-in</dt>
            <dd className="text-xs text-ink">{formatDate(session?.user.last_login_at)}</dd>
          </div>
          <div>
            <dt className="text-2xs text-ink-subtle">Session expires</dt>
            <dd className="text-xs text-ink">{formatRelativeTime(session?.expires_at)}</dd>
          </div>
        </dl>

        <Divider />

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Current password" htmlFor="current-password">
            <Input
              id="current-password"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(event) => setCurrent(event.target.value)}
            />
          </Field>
          <Field
            label="New password"
            htmlFor="new-password"
            hint="At least 12 characters, mixing three character classes."
          >
            <Input
              id="new-password"
              type="password"
              autoComplete="new-password"
              value={next}
              onChange={(event) => setNext(event.target.value)}
            />
          </Field>
        </div>

        {error ? <InlineError error={error} /> : null}

        <div className="flex flex-wrap items-center justify-end gap-2">
          <Button onClick={revokeAll}>Sign out everywhere</Button>
          <Button
            variant="primary"
            onClick={changePassword}
            loading={busy}
            disabled={!current || next.length < 12}
          >
            Change password
          </Button>
        </div>
        <p className="text-2xs text-ink-subtle">
          Changing your password revokes every active session, including this one.
        </p>
      </div>
    </Panel>
  );
}

function ScoringForm({
  siteId,
  settings,
  canEdit,
  onSaved,
}: {
  siteId: string;
  settings: ScoringSettings;
  canEdit: boolean;
  onSaved: () => void;
}) {
  const [weights, setWeights] = useState<Record<string, string>>({});
  const [thresholds, setThresholds] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    setWeights(
      Object.fromEntries(Object.entries(settings.weights).map(([key, value]) => [key, String(value)])),
    );
    setThresholds(
      Object.fromEntries(
        Object.entries(settings.thresholds).map(([key, value]) => [key, String(value)]),
      ),
    );
  }, [settings]);

  const total = Object.values(weights).reduce((sum, value) => sum + (Number(value) || 0), 0);
  const balanced = Math.abs(total - 1) < 1e-6;

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await api.put(`/sites/${siteId}/scoring-settings`, {
        weights: Object.fromEntries(Object.entries(weights).map(([key, value]) => [key, Number(value)])),
        thresholds: Object.fromEntries(
          Object.entries(thresholds).map(([key, value]) => [key, Number(value)]),
        ),
      });
      onSaved();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  function reset() {
    setWeights(
      Object.fromEntries(
        Object.entries({
          demand: 0.2,
          relevance: 0.3,
          intent: 0.25,
          opportunity: 0.15,
          trend: 0.1,
        }).map(([key, value]) => [key, String(value)]),
      ),
    );
    setThresholds(
      Object.fromEntries(
        Object.entries(settings.threshold_defaults).map(([key, value]) => [key, String(value)]),
      ),
    );
  }

  return (
    <div className="flex flex-col gap-4 p-4">
      <Notice tone="info" title={`Rule version ${settings.rule_version}`}>
        <ul className="list-disc space-y-0.5 pl-4">
          {settings.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </Notice>

      <div>
        <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
          Component weights
        </h3>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
          {Object.entries(weights).map(([key, value]) => (
            <Field key={key} label={humanise(key)} htmlFor={`weight-${key}`}>
              <Input
                id={`weight-${key}`}
                type="number"
                step="0.05"
                min="0"
                max="1"
                value={value}
                onChange={(event) =>
                  setWeights((current) => ({ ...current, [key]: event.target.value }))
                }
                disabled={!canEdit}
              />
            </Field>
          ))}
        </div>
        <p className={balanced ? "mt-2 text-2xs text-positive" : "mt-2 text-2xs text-negative"}>
          Total {total.toFixed(2)} — must be exactly 1.00.
        </p>
      </div>

      <Divider />

      <div>
        <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
          Detection thresholds
        </h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          {Object.entries(thresholds).map(([key, value]) => (
            <Field
              key={key}
              label={humanise(key)}
              htmlFor={`threshold-${key}`}
              hint={`Default ${settings.threshold_defaults[key] ?? "—"}`}
            >
              <Input
                id={`threshold-${key}`}
                type="number"
                step="any"
                value={value}
                onChange={(event) =>
                  setThresholds((current) => ({ ...current, [key]: event.target.value }))
                }
                disabled={!canEdit}
              />
            </Field>
          ))}
        </div>
      </div>

      {error ? <InlineError error={error} /> : null}

      <div className="flex flex-wrap items-center justify-end gap-2">
        <Button onClick={reset} disabled={!canEdit}>
          Restore defaults
        </Button>
        <Button variant="primary" onClick={save} loading={busy} disabled={!canEdit || !balanced}>
          Save scoring settings
        </Button>
      </div>
      <p className="text-2xs text-ink-subtle">
        Changes apply to the next detection run. Hard business exclusions are not weighted and cannot be
        tuned here: they are enforced outside the score. The exact formulas are documented in
        docs/scoring.md.
      </p>
    </div>
  );
}

function DataRetentionPanel() {
  const { activeSite, can, toast } = useApp();
  const [source, setSource] = useState("gsc_csv");
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function deleteData() {
    if (!activeSite) return;
    setBusy(true);
    setError(null);
    try {
      await api.del(`/sites/${activeSite.id}/search/data?source=${source}`);
      setConfirmOpen(false);
      toast({ tone: "success", title: "Stored search data deleted" });
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Panel>
        <PanelHeader
          title="Data retention"
          description="RankSEO stores only what it needs: search performance rows, page snapshots and audit events. Tokens are encrypted and never logged."
        />
        <div className="flex flex-col gap-4 p-4">
          <dl className="grid grid-cols-1 gap-3 text-2xs text-ink-muted sm:grid-cols-3">
            <div>
              <dt className="font-medium text-ink">Search rows</dt>
              <dd>Kept until deleted here. Each row records its source and import.</dd>
            </div>
            <div>
              <dt className="font-medium text-ink">Page snapshots</dt>
              <dd>One immutable snapshot per page per crawl, so changes over time stay visible.</dd>
            </div>
            <div>
              <dt className="font-medium text-ink">Audit events</dt>
              <dd>Append-only and never deleted by the application.</dd>
            </div>
          </dl>

          <Divider />

          <div className="flex flex-wrap items-end gap-2">
            <Field label="Delete stored search data from" htmlFor="delete-source">
              <Select
                id="delete-source"
                value={source}
                onChange={(event) => setSource(event.target.value)}
                className="w-56"
              >
                <option value="gsc_csv">CSV imports</option>
                <option value="gsc_api">Search Console API syncs</option>
                <option value="fixture">Synthetic demo data</option>
              </Select>
            </Field>
            <Button
              variant="danger"
              onClick={() => setConfirmOpen(true)}
              disabled={!can("owner") || !activeSite}
              title={can("owner") ? undefined : "Only an owner can delete stored data"}
            >
              Delete data
            </Button>
          </div>
          {error ? <InlineError error={error} /> : null}
        </div>
      </Panel>

      <Dialog
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        title="Delete stored search data?"
        description={`This permanently removes every ${source} row for ${
          activeSite?.name ?? "this website"
        }, across all grains. Opportunities already created are kept but will not recompute until data is re-ingested.`}
        footer={
          <>
            <Button onClick={() => setConfirmOpen(false)}>Cancel</Button>
            <Button variant="danger" onClick={deleteData} loading={busy}>
              Delete permanently
            </Button>
          </>
        }
      />
    </>
  );
}

function InviteDialog({
  open,
  workspaceId,
  onClose,
  onInvited,
}: {
  open: boolean;
  workspaceId: string;
  onClose: () => void;
  onInvited: (member: Membership) => void;
}) {
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function invite() {
    setBusy(true);
    setError(null);
    try {
      const member = await api.post<Membership>(`/workspaces/${workspaceId}/members`, {
        email: email.trim(),
        full_name: fullName.trim() || null,
        role,
      });
      setEmail("");
      setFullName("");
      onInvited(member);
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
      title="Add a workspace member"
      description="RankSEO does not send email in this batch, so it generates an initial password for you to share securely."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={invite} loading={busy} disabled={!email.includes("@")}>
            Add member
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Email" htmlFor="invite-email" required>
          <Input
            id="invite-email"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </Field>
        <Field label="Name" htmlFor="invite-name">
          <Input id="invite-name" value={fullName} onChange={(event) => setFullName(event.target.value)} />
        </Field>
        <Field label="Role" htmlFor="invite-role" required>
          <Select
            id="invite-role"
            value={role}
            onChange={(event) => setRole(event.target.value as Role)}
          >
            <option value="viewer">Viewer — read-only</option>
            <option value="editor">Editor — manages site data</option>
            <option value="owner">Owner — full control</option>
          </Select>
        </Field>
        {error ? <InlineError error={error} /> : null}
      </div>
    </Dialog>
  );
}
