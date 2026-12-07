"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { api, buildQuery, fetcher } from "@/lib/api";
import { formatDateTime, formatRelativeTime, humanise, NO_DATA } from "@/lib/format";
import type { AuditEvent, Job, Paginated } from "@/lib/types";

const LIMIT = 50;

const ACTION_GROUPS = [
  { value: "", label: "All activity" },
  { value: "auth.", label: "Authentication" },
  { value: "site.", label: "Websites" },
  { value: "business_profile.", label: "Business profiles" },
  { value: "crawl.", label: "Crawls" },
  { value: "search.", label: "Search data" },
  { value: "opportunity", label: "Opportunity reviews" },
  { value: "integration.", label: "Integrations" },
  { value: "membership.", label: "Memberships" },
];

export default function ActivityPage() {
  const { activeWorkspace, can, toast } = useApp();
  const [tab, setTab] = useState<"audit" | "jobs">("audit");
  const [action, setAction] = useState("");
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [offset, setOffset] = useState(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebounced(search);
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const auditKey =
    activeWorkspace && tab === "audit"
      ? `/workspaces/${activeWorkspace.id}/audit${buildQuery({
          limit: LIMIT,
          offset,
          action: action || undefined,
          search: debounced || undefined,
        })}`
      : null;
  const auditQuery = useSWR<Paginated<AuditEvent>>(auditKey, fetcher, {
    revalidateOnFocus: false,
    keepPreviousData: true,
  });

  const jobsKey =
    activeWorkspace && tab === "jobs"
      ? `/workspaces/${activeWorkspace.id}/jobs${buildQuery({ limit: LIMIT, offset })}`
      : null;
  const jobsQuery = useSWR<Paginated<Job>>(jobsKey, fetcher, {
    revalidateOnFocus: false,
    refreshInterval: tab === "jobs" ? 5000 : 0,
    keepPreviousData: true,
  });

  async function cancelJob(job: Job) {
    try {
      await api.post(`/jobs/${job.id}/cancel`);
      toast({ tone: "info", title: "Cancellation requested" });
      await jobsQuery.mutate();
    } catch (caught) {
      toast({
        tone: "error",
        title: "Could not cancel",
        description: caught instanceof Error ? caught.message : undefined,
      });
    }
  }

  if (!activeWorkspace) {
    return (
      <>
        <PageHeader title="Activity log" />
        <Panel>
          <EmptyState title="Select a workspace" description="Choose a website from the switcher." />
        </Panel>
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Activity log"
        description="An append-only record of every change in this workspace, plus the background jobs that produced the data. Credentials are redacted before anything is written."
      />

      <div className="mb-4 flex flex-wrap gap-1.5" role="tablist" aria-label="Activity views">
        {(
          [
            { value: "audit", label: "Audit trail" },
            { value: "jobs", label: "Background jobs" },
          ] as const
        ).map((item) => (
          <button
            key={item.value}
            type="button"
            role="tab"
            aria-selected={tab === item.value}
            onClick={() => {
              setTab(item.value);
              setOffset(0);
            }}
            className={
              tab === item.value
                ? "rounded-[5px] border border-accent bg-accent-soft px-2.5 py-1.5 text-xs font-medium text-accent-ink"
                : "rounded-[5px] border border-line px-2.5 py-1.5 text-xs text-ink-muted hover:bg-hover"
            }
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === "audit" ? (
        <Panel>
          <PanelHeader
            title="Audit trail"
            description={
              auditQuery.data ? `${auditQuery.data.meta.total} recorded events` : undefined
            }
          />
          <div className="flex flex-wrap items-end gap-2 border-b border-line px-4 py-3">
            <div>
              <label className="sr-only" htmlFor="action-filter">
                Activity type
              </label>
              <Select
                id="action-filter"
                value={action}
                onChange={(event) => {
                  setAction(event.target.value);
                  setOffset(0);
                }}
              >
                {ACTION_GROUPS.map((group) => (
                  <option key={group.value} value={group.value}>
                    {group.label}
                  </option>
                ))}
              </Select>
            </div>
            <div className="min-w-40 flex-1">
              <label className="sr-only" htmlFor="audit-search">
                Search
              </label>
              <Input
                id="audit-search"
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search summary, actor or action"
              />
            </div>
          </div>

          {auditQuery.error ? (
            <ErrorState error={auditQuery.error} onRetry={() => auditQuery.mutate()} />
          ) : auditQuery.isLoading && !auditQuery.data ? (
            <TableSkeleton rows={10} columns={4} />
          ) : (
            <>
              <DataTable
                caption="Audit trail"
                rows={auditQuery.data?.items ?? []}
                rowKey={(event) => event.id}
                emptyState={
                  <EmptyState
                    title="No activity recorded yet"
                    description="Every write in this workspace is recorded here, with who did it and what changed."
                  />
                }
                columns={[
                  {
                    key: "when",
                    header: "When",
                    width: "160px",
                    render: (event) => (
                      <Cell muted title={formatDateTime(event.created_at)}>
                        {formatRelativeTime(event.created_at)}
                      </Cell>
                    ),
                  },
                  {
                    key: "action",
                    header: "Action",
                    render: (event) => (
                      <Badge
                        tone={
                          event.action.includes("failed")
                            ? "negative"
                            : event.action.includes("deleted") || event.action.includes("archived")
                              ? "caution"
                              : "neutral"
                        }
                      >
                        {humanise(event.action)}
                      </Badge>
                    ),
                  },
                  {
                    key: "actor",
                    header: "Actor",
                    hideOnMobile: true,
                    render: (event) => <Cell muted>{event.actor_email ?? "system"}</Cell>,
                  },
                  {
                    key: "summary",
                    header: "Detail",
                    render: (event) => (
                      <div className="min-w-0">
                        <span className="block truncate text-ink">{event.summary ?? NO_DATA}</span>
                        {Object.keys(event.metadata_json ?? {}).length > 0 ? (
                          <details className="mt-0.5">
                            <summary className="cursor-pointer text-2xs text-ink-subtle hover:text-accent">
                              Show recorded values
                            </summary>
                            <pre className="mt-1 max-h-40 overflow-auto rounded-[4px] bg-surface-sunken p-2 font-mono text-2xs leading-4 text-ink-muted">
                              {JSON.stringify(event.metadata_json, null, 2)}
                            </pre>
                          </details>
                        ) : null}
                      </div>
                    ),
                  },
                ]}
              />
              {auditQuery.data ? (
                <Pagination
                  total={auditQuery.data.meta.total}
                  limit={auditQuery.data.meta.limit}
                  offset={auditQuery.data.meta.offset}
                  onOffsetChange={setOffset}
                  label="events"
                />
              ) : null}
            </>
          )}
        </Panel>
      ) : (
        <Panel>
          <PanelHeader
            title="Background jobs"
            description="Every crawl, sync, import and detection run. All network access happens here, never during a page request."
          />
          {jobsQuery.error ? (
            <ErrorState error={jobsQuery.error} onRetry={() => jobsQuery.mutate()} />
          ) : jobsQuery.isLoading && !jobsQuery.data ? (
            <TableSkeleton rows={8} columns={6} />
          ) : (
            <>
              <DataTable
                caption="Background jobs"
                rows={jobsQuery.data?.items ?? []}
                rowKey={(job) => job.id}
                emptyState={
                  <EmptyState
                    title="No jobs yet"
                    description="Start a crawl, a sync or an opportunity run and it will appear here with live progress."
                  />
                }
                columns={[
                  {
                    key: "kind",
                    header: "Job",
                    render: (job) => (
                      <div className="min-w-0">
                        <span className="block text-ink">{humanise(job.kind)}</span>
                        <span className="block font-mono text-2xs text-ink-subtle">
                          {job.id.slice(0, 12)}
                        </span>
                      </div>
                    ),
                  },
                  {
                    key: "status",
                    header: "Status",
                    render: (job) => (
                      <Badge
                        tone={
                          job.status === "succeeded"
                            ? "positive"
                            : job.status === "failed"
                              ? "negative"
                              : job.status === "cancelled"
                                ? "neutral"
                                : "accent"
                        }
                      >
                        {humanise(job.status)}
                      </Badge>
                    ),
                  },
                  {
                    key: "progress",
                    header: "Progress",
                    render: (job) =>
                      ["running", "queued", "cancelling"].includes(job.status) ? (
                        <div className="flex items-center gap-2">
                          <div className="h-1.5 w-20 overflow-hidden rounded-full bg-surface-sunken">
                            <div
                              className="h-full rounded-full bg-accent transition-[width]"
                              style={{ width: `${Math.round(job.progress * 100)}%` }}
                            />
                          </div>
                          <span className="text-2xs text-ink-subtle">
                            {Math.round(job.progress * 100)}%
                          </span>
                        </div>
                      ) : (
                        <Cell muted>{job.progress_message ?? NO_DATA}</Cell>
                      ),
                  },
                  {
                    key: "attempts",
                    header: "Attempts",
                    align: "right",
                    hideOnMobile: true,
                    render: (job) => (
                      <Cell muted title="Failures are retried with exponential backoff and jitter">
                        {job.attempts}/{job.max_attempts}
                      </Cell>
                    ),
                  },
                  {
                    key: "queued",
                    header: "Queued",
                    hideOnMobile: true,
                    render: (job) => <Cell muted>{formatRelativeTime(job.queued_at)}</Cell>,
                  },
                  {
                    key: "detail",
                    header: "Result",
                    render: (job) =>
                      job.error ? (
                        <details>
                          <summary className="cursor-pointer text-2xs text-negative">Error</summary>
                          <pre className="mt-1 max-h-32 overflow-auto rounded-[4px] bg-negative-soft p-2 font-mono text-2xs text-negative">
                            {job.error}
                          </pre>
                        </details>
                      ) : Object.keys(job.result ?? {}).length > 0 ? (
                        <details>
                          <summary className="cursor-pointer text-2xs text-ink-subtle hover:text-accent">
                            Show result
                          </summary>
                          <pre className="mt-1 max-h-32 overflow-auto rounded-[4px] bg-surface-sunken p-2 font-mono text-2xs text-ink-muted">
                            {JSON.stringify(job.result, null, 2)}
                          </pre>
                        </details>
                      ) : (
                        <Cell muted>{NO_DATA}</Cell>
                      ),
                  },
                  {
                    key: "actions",
                    header: "",
                    align: "right",
                    srHeader: "Actions",
                    render: (job) =>
                      ["queued", "running"].includes(job.status) ? (
                        <Button size="sm" variant="danger" onClick={() => cancelJob(job)} disabled={!can("editor")}>
                          Cancel
                        </Button>
                      ) : null,
                  },
                ]}
              />
              {jobsQuery.data ? (
                <Pagination
                  total={jobsQuery.data.meta.total}
                  limit={jobsQuery.data.meta.limit}
                  offset={jobsQuery.data.meta.offset}
                  onOffsetChange={setOffset}
                  label="jobs"
                />
              ) : null}
            </>
          )}
          <div className="border-t border-line px-4 py-3">
            <Notice tone="info">
              Jobs are claimed from the database with a lock, carry an idempotency key to prevent
              duplicate concurrent work, retry failures with backoff, and can be cancelled mid-run.
            </Notice>
          </div>
        </Panel>
      )}
    </>
  );
}
