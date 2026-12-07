"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { api, buildQuery, fetcher } from "@/lib/api";
import { formatRelativeTime, humanise, NO_DATA, pathOf, technicalIssueStatusTone, technicalSeverityTone } from "@/lib/format";
import type { Paginated, TechnicalHealth, TechnicalIssue } from "@/lib/types";

const LIMIT = 50;
const CATEGORY_LABELS: Record<string, string> = {
  crawling_indexing: "Crawling & indexing",
  metadata_onpage: "Metadata & on-page",
  canonical_international: "Canonical & international",
  structured_data: "Structured data",
  links_architecture: "Links & architecture",
  performance_accessibility: "Performance & accessibility",
};

export default function TechnicalPage() {
  const { activeSite, can, toast } = useApp();
  const [severity, setSeverity] = useState("");
  const [category, setCategory] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const [auditing, setAuditing] = useState(false);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Technical SEO" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view its technical health." />
      </>
    );
  }

  const siteId = activeSite.id;
  const healthQuery = useSWR<TechnicalHealth>(`/sites/${siteId}/technical/health`, (p: string) => fetcher<TechnicalHealth>(p));
  const query = buildQuery({ limit: LIMIT, offset, severity: severity || undefined, category: category || undefined, status: status || undefined });
  const issuesQuery = useSWR<Paginated<TechnicalIssue>>(
    `/sites/${siteId}/technical/issues${query}`,
    (p: string) => fetcher<Paginated<TechnicalIssue>>(p),
    { revalidateOnFocus: false, keepPreviousData: true },
  );

  async function runAudit() {
    setAuditing(true);
    try {
      await api.post(`/sites/${siteId}/technical/audits`, {});
      toast({ tone: "success", title: "Technical audit queued." });
    } catch (err) {
      toast({ tone: "error", title: "Could not queue audit", description: err instanceof Error ? err.message : undefined });
    } finally {
      setAuditing(false);
    }
  }

  const health = healthQuery.data;

  return (
    <>
      <PageHeader
        title="Technical SEO"
        description="A deterministic rule audit of this site's current crawl inventory — RankSEO's own heuristic health score, not a Google ranking signal."
        actions={
          <Button variant="primary" disabled={!can("editor")} loading={auditing} onClick={runAudit}>
            Run audit
          </Button>
        }
      />

      {health ? (
        <div className="grid grid-cols-2 gap-3 p-4 sm:grid-cols-3 lg:grid-cols-7">
          <Panel className="col-span-2 flex flex-col items-center justify-center py-5 sm:col-span-1">
            <span className="text-3xl font-semibold text-ink">{health.overall_score ?? NO_DATA}</span>
            <span className="mt-1 text-xs text-ink-subtle">Overall score{health.is_provisional ? " (provisional)" : ""}</span>
          </Panel>
          {Object.entries(health.categories).map(([key, cat]) => (
            <Panel key={key} className="flex flex-col items-center justify-center py-5">
              <span className="text-xl font-medium text-ink">{cat.score}</span>
              <span className="mt-1 text-center text-[11px] leading-tight text-ink-subtle">{CATEGORY_LABELS[key] ?? humanise(key)}</span>
              {cat.open_issue_count > 0 ? (
                <span className="mt-1 text-[10px] text-ink-subtle">{cat.open_issue_count} issue type(s)</span>
              ) : null}
            </Panel>
          ))}
        </div>
      ) : null}
      {health && health.coverage.pages_total === 0 ? (
        <p className="px-4 text-xs text-ink-subtle">No crawled pages yet — run a crawl before the health score is meaningful.</p>
      ) : null}

      <div className="flex flex-wrap gap-2 px-4 py-2">
        <Select value={severity} onChange={(e) => { setSeverity(e.target.value); setOffset(0); }}>
          <option value="">All severities</option>
          {["critical", "high", "medium", "low", "info"].map((s) => (
            <option key={s} value={s}>{humanise(s)}</option>
          ))}
        </Select>
        <Select value={category} onChange={(e) => { setCategory(e.target.value); setOffset(0); }}>
          <option value="">All categories</option>
          {Object.entries(CATEGORY_LABELS).map(([k, label]) => (
            <option key={k} value={k}>{label}</option>
          ))}
        </Select>
        <Select value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
          <option value="">All open statuses</option>
          <option value="detected,reviewed,fix_proposed,approved,applied,failed_remediation">Open</option>
          <option value="resolved">Resolved</option>
          <option value="false_positive">False positive</option>
          <option value="accepted_risk">Accepted risk</option>
          <option value="deferred">Deferred</option>
        </Select>
      </div>

      {issuesQuery.isLoading ? (
        <TableSkeleton rows={8} columns={6} />
      ) : issuesQuery.error ? (
        <ErrorState error={issuesQuery.error} onRetry={() => issuesQuery.mutate()} />
      ) : !issuesQuery.data || issuesQuery.data.items.length === 0 ? (
        <EmptyState title="No technical issues found" description="Run an audit after your next crawl to check again." />
      ) : (
        <Panel className="mt-1">
          <DataTable
            caption="Technical issues"
            rows={issuesQuery.data.items}
            rowKey={(row) => row.id}
            columns={[
              { key: "title", header: "Issue", render: (row) => <Cell title={row.page_url ?? undefined}>{row.title}</Cell> },
              { key: "page", header: "Page", render: (row) => <Cell muted>{row.page_url ? pathOf(row.page_url) : `${row.affected_page_count} pages`}</Cell>, hideOnMobile: true },
              { key: "category", header: "Category", render: (row) => <Cell muted>{CATEGORY_LABELS[row.category] ?? humanise(row.category)}</Cell>, hideOnMobile: true },
              { key: "severity", header: "Severity", render: (row) => <Badge tone={technicalSeverityTone(row.severity)}>{humanise(row.severity)}</Badge> },
              { key: "status", header: "Status", render: (row) => <Badge tone={technicalIssueStatusTone(row.status)}>{humanise(row.status)}</Badge> },
              { key: "detected", header: "Last seen", render: (row) => <Cell muted>{formatRelativeTime(row.last_detected_at)}</Cell> },
              {
                key: "open",
                header: "",
                render: (row) => (
                  <Button size="sm" onClick={() => setOpenId(row.id)}>Open</Button>
                ),
              },
            ]}
          />
          <Pagination total={issuesQuery.data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="issues" />
        </Panel>
      )}

      {openId ? (
        <IssueDrawer
          siteId={siteId}
          issueId={openId}
          canEdit={can("editor")}
          onClose={() => setOpenId(null)}
          onChanged={() => issuesQuery.mutate()}
          toast={toast}
        />
      ) : null}
    </>
  );
}

const TRANSITIONS: Record<string, string[]> = {
  detected: ["reviewed", "false_positive", "accepted_risk", "deferred"],
  reviewed: ["fix_proposed", "false_positive", "accepted_risk", "deferred", "detected"],
  fix_proposed: ["approved", "reviewed", "false_positive", "deferred"],
  approved: ["applied", "fix_proposed", "deferred"],
  applied: ["verified", "failed_remediation", "approved"],
  verified: ["resolved", "failed_remediation"],
  failed_remediation: ["fix_proposed", "deferred", "accepted_risk"],
  resolved: ["detected", "reviewed"],
  false_positive: ["detected", "reviewed"],
  accepted_risk: ["detected", "reviewed"],
  deferred: ["detected", "reviewed", "fix_proposed"],
};

function IssueDrawer({
  siteId, issueId, canEdit, onClose, onChanged, toast,
}: {
  siteId: string;
  issueId: string;
  canEdit: boolean;
  onClose: () => void;
  onChanged: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
}) {
  const query = useSWR<{ issue: TechnicalIssue }>(
    `/sites/${siteId}/technical/issues/${issueId}`,
    (p: string) => fetcher<{ issue: TechnicalIssue }>(p),
  );
  const [busy, setBusy] = useState(false);
  const issue = query.data?.issue;

  async function move(next: string) {
    setBusy(true);
    try {
      await api.patch(`/sites/${siteId}/technical/issues/${issueId}`, { status: next });
      toast({ tone: "success", title: `Moved to ${humanise(next)}.` });
      query.mutate();
      onChanged();
    } catch (err) {
      toast({ tone: "error", title: "Could not update issue", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-ink/20" onClick={onClose}>
      <div className="h-full w-full max-w-xl overflow-y-auto bg-surface shadow-xl" onClick={(e) => e.stopPropagation()}>
        <PanelHeader title={issue?.title ?? "Issue"} description={issue?.page_url ?? undefined} actions={<Button size="sm" onClick={onClose}>Close</Button>} />
        {!issue ? (
          <div className="p-4"><TableSkeleton rows={4} columns={1} /></div>
        ) : (
          <div className="space-y-4 p-4 text-sm">
            <div className="flex items-center gap-2">
              <Badge tone={technicalSeverityTone(issue.severity)}>{humanise(issue.severity)}</Badge>
              <Badge tone={technicalIssueStatusTone(issue.status)}>{humanise(issue.status)}</Badge>
              {issue.reopen_count > 0 ? <Badge tone="caution">Reopened {issue.reopen_count}x</Badge> : null}
            </div>
            <p className="text-ink-muted">{issue.remediation}</p>
            {issue.affected_page_count > 1 ? (
              <p className="text-xs text-ink-subtle">Affects {issue.affected_page_count} pages.</p>
            ) : null}
            <dl className="grid grid-cols-2 gap-2 text-xs">
              <dt className="text-ink-subtle">Rule</dt>
              <dd className="text-right">{issue.rule_id} (v{issue.rule_version})</dd>
              <dt className="text-ink-subtle">First detected</dt>
              <dd className="text-right">{formatRelativeTime(issue.first_detected_at)}</dd>
              <dt className="text-ink-subtle">Last detected</dt>
              <dd className="text-right">{formatRelativeTime(issue.last_detected_at)}</dd>
              <dt className="text-ink-subtle">Requires human verification</dt>
              <dd className="text-right">{issue.requires_verification ? "Yes" : "No"}</dd>
            </dl>
            {canEdit ? (
              <div className="flex flex-wrap gap-2 border-t border-line pt-3">
                {(TRANSITIONS[issue.status] ?? []).map((next) => (
                  <Button key={next} size="sm" loading={busy} onClick={() => move(next)}>
                    {humanise(next)}
                  </Button>
                ))}
              </div>
            ) : null}
          </div>
        )}
      </div>
    </div>
  );
}
