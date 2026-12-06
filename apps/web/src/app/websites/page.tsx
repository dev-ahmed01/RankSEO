"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Checkbox, Divider, Field, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { Dialog, Drawer } from "@/components/ui/overlay";
import { EmptyState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher, waitForJob } from "@/lib/api";
import { formatCount, formatDate, formatRelativeTime } from "@/lib/format";
import type { Site, VerificationInstructions, Workspace } from "@/lib/types";
import { BusinessProfileForm } from "./business-profile-form";

export default function WebsitesPage() {
  const { sites, session, refreshSites, refreshSession, toast, can, setActiveSite } = useApp();
  const [addOpen, setAddOpen] = useState(false);
  const [verifySite, setVerifySite] = useState<Site | null>(null);
  const [profileSite, setProfileSite] = useState<Site | null>(null);
  const [archiveSite, setArchiveSite] = useState<Site | null>(null);

  const workspaces = session?.workspaces ?? [];
  const isLoading = !session;

  return (
    <>
      <PageHeader
        title="Websites"
        description="Register the websites you are authorised to analyse. A site must be verified before RankSEO will crawl it or import live search data."
        actions={
          <Button variant="primary" onClick={() => setAddOpen(true)} disabled={!can("editor")}>
            Add website
          </Button>
        }
      />

      {!can("editor") ? (
        <Notice tone="info" className="mb-4">
          You have the viewer role in the active workspace, so adding and editing websites is
          disabled. An owner can change your role in Settings.
        </Notice>
      ) : null}

      <Panel>
        <PanelHeader
          title="Registered websites"
          description={`${sites.length} website${sites.length === 1 ? "" : "s"} across ${workspaces.length} workspace${
            workspaces.length === 1 ? "" : "s"
          }`}
        />
        {isLoading ? (
          <TableSkeleton rows={4} columns={6} />
        ) : sites.length === 0 ? (
          <EmptyState
            title="No websites registered"
            description="Add the HTTPS origin or URL prefix you are authorised to analyse. For a guided tour without touching a real website, run the seed command to create two labelled demonstration businesses."
            action={
              <Button variant="primary" onClick={() => setAddOpen(true)} disabled={!can("editor")}>
                Add your first website
              </Button>
            }
          />
        ) : (
          <DataTable
            caption="Registered websites"
            rows={sites}
            rowKey={(site) => site.id}
            columns={[
              {
                key: "name",
                header: "Website",
                render: (site) => (
                  <div className="min-w-0">
                    <button
                      type="button"
                      onClick={() => setActiveSite(site.id)}
                      className="block max-w-full truncate text-left font-medium text-accent hover:underline"
                    >
                      {site.name}
                    </button>
                    <span className="block truncate font-mono text-2xs text-ink-subtle">
                      {site.url_prefix}
                    </span>
                  </div>
                ),
              },
              {
                key: "workspace",
                header: "Workspace",
                hideOnMobile: true,
                render: (site) => {
                  const workspace = workspaces.find((item) => item.id === site.workspace_id);
                  return (
                    <span className="flex items-center gap-1.5">
                      <Cell muted>{workspace?.name ?? "—"}</Cell>
                      {workspace?.kind === "demo" ? <Badge tone="caution">Demo</Badge> : null}
                    </span>
                  );
                },
              },
              {
                key: "verification",
                header: "Verification",
                render: (site) =>
                  site.is_verified ? (
                    <Badge tone="positive" title={`Verified via ${site.verification_method}`}>
                      Verified
                    </Badge>
                  ) : (
                    <Badge tone="caution">Not verified</Badge>
                  ),
              },
              {
                key: "authorisation",
                header: "Authorisation",
                hideOnMobile: true,
                render: (site) =>
                  site.authorisation_confirmed ? (
                    <Badge tone="positive">Confirmed</Badge>
                  ) : (
                    <Badge tone="neutral">Pending</Badge>
                  ),
              },
              {
                key: "pages",
                header: "Pages",
                align: "right",
                hideOnMobile: true,
                render: (site) => formatCount(site.page_count),
              },
              {
                key: "crawl",
                header: "Last crawl",
                hideOnMobile: true,
                render: (site) => (
                  <Cell muted>
                    {site.last_crawl_at ? formatRelativeTime(site.last_crawl_at) : "Never"}
                  </Cell>
                ),
              },
              {
                key: "actions",
                header: "",
                align: "right",
                srHeader: "Actions",
                render: (site) => (
                  <div className="flex justify-end gap-1.5">
                    <Button size="sm" onClick={() => setProfileSite(site)}>
                      Business profile
                    </Button>
                    <Button
                      size="sm"
                      variant={site.is_verified ? "ghost" : "primary"}
                      onClick={() => setVerifySite(site)}
                      disabled={!can("editor")}
                    >
                      {site.is_verified ? "Verification" : "Verify"}
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      onClick={() => setArchiveSite(site)}
                      disabled={!can("owner")}
                      title={can("owner") ? "Archive this website" : "Only an owner can archive a website"}
                    >
                      Archive
                    </Button>
                  </div>
                ),
              },
            ]}
          />
        )}
      </Panel>

      <AddSiteDialog
        open={addOpen}
        workspaces={workspaces}
        onClose={() => setAddOpen(false)}
        onCreated={async (site) => {
          setAddOpen(false);
          await refreshSites();
          setActiveSite(site.id);
          toast({ tone: "success", title: "Website registered", description: site.url_prefix });
          setVerifySite(site);
        }}
      />

      <VerificationDrawer
        site={verifySite}
        onClose={() => setVerifySite(null)}
        onVerified={async () => {
          await refreshSites();
          toast({ tone: "success", title: "Ownership verified" });
        }}
      />

      <Drawer
        open={Boolean(profileSite)}
        onClose={() => setProfileSite(null)}
        title="Business profile"
        subtitle={profileSite?.name}
        width="max-w-2xl"
      >
        {profileSite ? (
          <BusinessProfileForm
            site={profileSite}
            canEdit={can("editor")}
            onSaved={() => {
              toast({ tone: "success", title: "Business profile saved" });
              setProfileSite(null);
            }}
          />
        ) : null}
      </Drawer>

      <ArchiveDialog
        site={archiveSite}
        onClose={() => setArchiveSite(null)}
        onArchived={async () => {
          setArchiveSite(null);
          await Promise.all([refreshSites(), refreshSession()]);
          toast({ tone: "success", title: "Website archived" });
        }}
      />
    </>
  );
}

/* ------------------------------------------------------------------- add */
function AddSiteDialog({
  open,
  workspaces,
  onClose,
  onCreated,
}: {
  open: boolean;
  workspaces: Workspace[];
  onClose: () => void;
  onCreated: (site: Site) => void;
}) {
  const editable = workspaces.filter((workspace) => workspace.role !== "viewer");
  const [workspaceId, setWorkspaceId] = useState(editable[0]?.id ?? "");
  const [name, setName] = useState("");
  const [urlPrefix, setUrlPrefix] = useState("https://");
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit() {
    setSubmitting(true);
    setError(null);
    try {
      const site = await api.post<Site>(`/workspaces/${workspaceId}/sites`, {
        name: name.trim(),
        url_prefix: urlPrefix.trim(),
        authorisation_confirmed: confirmed,
      });
      setName("");
      setUrlPrefix("https://");
      setConfirmed(false);
      onCreated(site);
    } catch (caught) {
      setError(caught);
    } finally {
      setSubmitting(false);
    }
  }

  const ready = Boolean(workspaceId && name.trim() && /^https?:\/\/.+/.test(urlPrefix.trim()));

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add a website"
      description="RankSEO only analyses websites you are authorised to analyse."
      width="max-w-lg"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={submitting} disabled={!ready}>
            Register website
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Workspace" htmlFor="workspace" required>
          <Select
            id="workspace"
            value={workspaceId}
            onChange={(event) => setWorkspaceId(event.target.value)}
          >
            {editable.map((workspace) => (
              <option key={workspace.id} value={workspace.id}>
                {workspace.name}
                {workspace.kind === "demo" ? " (demo)" : ""}
              </option>
            ))}
          </Select>
        </Field>

        <Field label="Website name" htmlFor="site-name" required>
          <Input
            id="site-name"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Northgate Student Living"
          />
        </Field>

        <Field
          label="HTTPS origin or URL prefix"
          htmlFor="url-prefix"
          required
          hint="Everything inside this prefix is in scope for crawling. For example https://example.com/ or https://example.com/uk/."
        >
          <Input
            id="url-prefix"
            value={urlPrefix}
            onChange={(event) => setUrlPrefix(event.target.value)}
            placeholder="https://example.com/"
            inputMode="url"
          />
        </Field>

        <Divider />

        <Checkbox
          id="authorisation"
          checked={confirmed}
          onChange={(event) => setConfirmed(event.target.checked)}
          label="I am authorised to have RankSEO analyse this website"
          description="Crawling and live data import stay blocked until this is confirmed by an owner and ownership is verified. Google Search Console permission alone is not treated as authorisation."
        />

        {error ? <InlineError error={error} /> : null}
      </div>
    </Dialog>
  );
}

/* ----------------------------------------------------------- verification */
const METHOD_LABELS = {
  well_known: "Upload a file (.well-known)",
  dns_txt: "Add a DNS TXT record",
  google_property: "Use a Google Search Console property",
} as const;

function VerificationDrawer({
  site,
  onClose,
  onVerified,
}: {
  site: Site | null;
  onClose: () => void;
  onVerified: () => void;
}) {
  const { can, toast } = useApp();
  const [method, setMethod] = useState<keyof typeof METHOD_LABELS>("well_known");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [checkResult, setCheckResult] = useState<string | null>(null);

  const key = site ? `/sites/${site.id}/verify` : null;
  const { data, isLoading, mutate } = useSWR<VerificationInstructions[]>(key, fetcher, {
    revalidateOnFocus: false,
  });

  const challenge = data?.find((item) => item.method === method) ?? null;

  async function startVerification() {
    if (!site) return;
    setBusy(true);
    setError(null);
    try {
      await api.post<VerificationInstructions>(`/sites/${site.id}/verify`, {
        method,
        authorisation_confirmed: true,
      });
      await mutate();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function runCheck() {
    if (!site) return;
    setBusy(true);
    setError(null);
    setCheckResult(null);
    try {
      const result = await api.post<{ verified: boolean; detail: string; job_id: string | null }>(
        `/sites/${site.id}/verify/check?method=${method}`,
      );
      if (result.job_id) {
        const outcome = await waitForJob(result.job_id);
        const verified = Boolean((outcome.result as { verified?: boolean }).verified);
        setCheckResult(
          verified
            ? "Verified. RankSEO can now crawl this website."
            : String((outcome.result as { detail?: string }).detail ?? outcome.error ?? "Not verified yet."),
        );
        if (verified) onVerified();
      } else {
        setCheckResult(result.detail);
        if (result.verified) onVerified();
      }
      await mutate();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function copyToken() {
    if (!challenge) return;
    try {
      await navigator.clipboard.writeText(challenge.expected_value);
      toast({ tone: "success", title: "Token copied" });
    } catch {
      toast({ tone: "error", title: "Could not copy", description: "Select and copy it manually." });
    }
  }

  return (
    <Drawer
      open={Boolean(site)}
      onClose={onClose}
      title="Verify ownership"
      subtitle={site?.url_prefix}
      width="max-w-xl"
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          {challenge ? (
            <Button variant="primary" onClick={runCheck} loading={busy} disabled={!can("editor")}>
              Run check
            </Button>
          ) : (
            <Button variant="primary" onClick={startVerification} loading={busy} disabled={!can("editor")}>
              Get a token
            </Button>
          )}
        </>
      }
    >
      <div className="flex flex-col gap-4 p-4">
        {site?.is_verified ? (
          <Notice tone="success" title="This website is verified">
            Verified {formatDate(site.verified_at)} using{" "}
            {METHOD_LABELS[(site.verification_method as keyof typeof METHOD_LABELS) ?? "well_known"] ??
              site.verification_method}
            .
          </Notice>
        ) : (
          <Notice tone="warning" title="Verification required">
            Live crawling and Search Console import stay blocked until ownership is verified. This
            protects website owners from unauthorised crawling.
          </Notice>
        )}

        <Field label="Verification method" htmlFor="method">
          <Select
            id="method"
            value={method}
            onChange={(event) => setMethod(event.target.value as keyof typeof METHOD_LABELS)}
          >
            {Object.entries(METHOD_LABELS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        </Field>

        {isLoading ? (
          <TableSkeleton rows={2} columns={2} />
        ) : challenge ? (
          <div className="flex flex-col gap-3">
            <div className="rounded-[5px] border border-line bg-surface-sunken p-3">
              <p className="text-xs text-ink-muted">{challenge.instructions}</p>
              <p className="mt-2 text-2xs tracking-wide text-ink-subtle uppercase">Location</p>
              <p className="font-mono text-xs break-all text-ink">{challenge.location}</p>
              <p className="mt-2 text-2xs tracking-wide text-ink-subtle uppercase">Value</p>
              <div className="mt-0.5 flex items-start gap-2">
                <code className="flex-1 rounded-[4px] border border-line bg-surface px-2 py-1 font-mono text-xs break-all text-ink">
                  {challenge.expected_value}
                </code>
                <Button size="sm" onClick={copyToken}>
                  Copy
                </Button>
              </div>
              <p className="mt-2 text-2xs text-ink-subtle">
                Token expires {formatDate(challenge.expires_at)}.
              </p>
            </div>

            {challenge.last_error ? (
              <Notice tone="warning" title="Last check did not pass">
                {challenge.last_error}
              </Notice>
            ) : null}
          </div>
        ) : (
          <p className="text-sm text-ink-muted">
            Request a token for this method, publish it on the website, then run the check.
          </p>
        )}

        {checkResult ? (
          <Notice tone={checkResult.toLowerCase().startsWith("verified") ? "success" : "warning"}>
            {checkResult}
          </Notice>
        ) : null}

        {error ? <InlineError error={error} /> : null}

        <Divider />
        <div className="text-2xs text-ink-subtle">
          <p className="font-medium text-ink-muted">How the check runs</p>
          <p className="mt-1">
            Verification requests use exactly the same hardened network path as the crawler: HTTPS
            only, private and metadata addresses blocked, the socket pinned to a validated public
            address, and response size and redirects bounded. There is no relaxed verification mode.
          </p>
        </div>
      </div>
    </Drawer>
  );
}

/* --------------------------------------------------------------- archive */
function ArchiveDialog({
  site,
  onClose,
  onArchived,
}: {
  site: Site | null;
  onClose: () => void;
  onArchived: () => void;
}) {
  const [confirmText, setConfirmText] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function archive() {
    if (!site) return;
    setBusy(true);
    setError(null);
    try {
      await api.del(`/sites/${site.id}`);
      setConfirmText("");
      onArchived();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={Boolean(site)}
      onClose={onClose}
      title="Archive this website?"
      description="Archiving hides the website from the switcher and stops new jobs. Stored crawl and search data is kept so history is not lost; use Settings to delete stored search data."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="danger"
            onClick={archive}
            loading={busy}
            disabled={confirmText.trim() !== site?.name}
          >
            Archive website
          </Button>
        </>
      }
    >
      <Field
        label={`Type the website name to confirm: ${site?.name ?? ""}`}
        htmlFor="confirm-archive"
      >
        <Input
          id="confirm-archive"
          value={confirmText}
          onChange={(event) => setConfirmText(event.target.value)}
        />
      </Field>
      {error ? <InlineError error={error} /> : null}
    </Dialog>
  );
}
