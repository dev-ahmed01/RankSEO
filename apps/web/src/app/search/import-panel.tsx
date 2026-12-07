"use client";

import { useRef, useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { Badge, Button, Field, Input, Panel, PanelHeader } from "@/components/ui/primitives";
import { EmptyState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { api, fetcher, waitForJob } from "@/lib/api";
import { formatCount, formatDate, formatRelativeTime, grainLabel, humanise } from "@/lib/format";
import type { ImportPreview, SearchCoverage, SearchImport } from "@/lib/types";

/**
 * CSV import: upload, preview (nothing is written yet), then apply through a
 * background job. The preview shows exactly what will be accepted and what was
 * rejected, with the reason for each rejection.
 */
export function ImportPanel({ siteId, onImported }: { siteId: string; onImported: () => void }) {
  const { can, toast, activeSite } = useApp();
  const fileRef = useRef<HTMLInputElement>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [filename, setFilename] = useState("");
  const [periodStart, setPeriodStart] = useState("");
  const [periodEnd, setPeriodEnd] = useState("");
  const [propertyId, setPropertyId] = useState(activeSite?.gsc_property_id ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [progress, setProgress] = useState<string | null>(null);

  const importsKey = `/sites/${siteId}/search/imports?limit=10`;
  const importsQuery = useSWR<SearchImport[]>(importsKey, fetcher, { revalidateOnFocus: false });
  const coverageQuery = useSWR<SearchCoverage>(`/sites/${siteId}/search/coverage`, fetcher, {
    revalidateOnFocus: false,
  });

  async function uploadForPreview(file: File) {
    setBusy(true);
    setError(null);
    setPreview(null);
    try {
      const formData = new FormData();
      formData.set("file", file);
      if (periodStart) formData.set("period_start", periodStart);
      if (periodEnd) formData.set("period_end", periodEnd);
      const result = await api.upload<ImportPreview>(
        `/sites/${siteId}/search/import/preview`,
        formData,
      );
      setPreview(result);
      setFilename(file.name);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  }

  async function applyImport() {
    if (!preview?.staging_token) return;
    setBusy(true);
    setError(null);
    setProgress("Queued");
    try {
      const formData = new FormData();
      formData.set("staging_token", preview.staging_token);
      formData.set("filename", filename || "upload.csv");
      if (periodStart) formData.set("period_start", periodStart);
      if (periodEnd) formData.set("period_end", periodEnd);
      if (propertyId) formData.set("property_id", propertyId);
      const record = await api.upload<SearchImport>(`/sites/${siteId}/search/import`, formData);

      const jobs = await api.get<{ items: { id: string; kind: string; status: string }[] }>(
        `/workspaces/${activeSite?.workspace_id}/jobs?kind=csv_import&limit=1`,
      );
      const job = jobs.items[0];
      if (job) {
        const outcome = await waitForJob(job.id, (state) =>
          setProgress(state.progress_message ?? state.status),
        );
        if (outcome.status === "succeeded") {
          toast({
            tone: "success",
            title: "Import applied",
            description: `${outcome.result.rows_accepted ?? record.rows_accepted} rows ingested`,
          });
        } else {
          toast({ tone: "error", title: `Import ${outcome.status}`, description: outcome.error ?? undefined });
        }
      }
      setPreview(null);
      if (fileRef.current) fileRef.current.value = "";
      await Promise.all([importsQuery.mutate(), coverageQuery.mutate()]);
      onImported();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
      setProgress(null);
    }
  }

  const needsPeriod = preview?.shape === "aggregate_period" && (!periodStart || !periodEnd);

  return (
    <div className="flex flex-col gap-4">
      <Panel>
        <PanelHeader
          title="Import a Search Console CSV export"
          description="Use this when a live Google connection is unavailable. Nothing is written until you apply the preview."
          actions={
            <a href="/api/v1/search/import-schema.csv" download>
              <Button size="sm">Download template</Button>
            </a>
          }
        />
        <div className="flex flex-col gap-4 p-4">
          <Notice tone="info" title="Which export to use">
            A file with a <code className="font-mono">date</code> column produces real daily records.
            Search Console&rsquo;s <code className="font-mono">Queries.csv</code> and{" "}
            <code className="font-mono">Pages.csv</code> have no dates, so they are stored as
            aggregate-period totals and are never expanded into fabricated daily rows. CTR in the file
            is ignored and recomputed as clicks ÷ impressions.
          </Notice>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <Field
              label="CSV file"
              htmlFor="csv-file"
              hint="UTF-8 CSV. Required columns: clicks, impressions."
              className="sm:col-span-3"
            >
              <input
                ref={fileRef}
                id="csv-file"
                type="file"
                accept=".csv,text/csv"
                disabled={!can("editor") || busy}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (file) void uploadForPreview(file);
                }}
                className="block w-full cursor-pointer rounded-[5px] border border-line-strong bg-surface px-2.5 py-1.5 text-xs text-ink file:mr-3 file:rounded-[4px] file:border-0 file:bg-surface-sunken file:px-2 file:py-1 file:text-xs file:text-ink-muted"
              />
            </Field>
            <Field
              label="Period start"
              htmlFor="period-start"
              hint="Only needed for an export without dates."
            >
              <Input
                id="period-start"
                type="date"
                value={periodStart}
                onChange={(event) => setPeriodStart(event.target.value)}
                disabled={!can("editor")}
              />
            </Field>
            <Field label="Period end" htmlFor="period-end">
              <Input
                id="period-end"
                type="date"
                value={periodEnd}
                onChange={(event) => setPeriodEnd(event.target.value)}
                disabled={!can("editor")}
              />
            </Field>
            <Field
              label="Search Console property"
              htmlFor="property-id"
              hint="Required, so the data is attributed to the property it came from."
            >
              <Input
                id="property-id"
                value={propertyId}
                onChange={(event) => setPropertyId(event.target.value)}
                placeholder="sc-domain:example.com"
                disabled={!can("editor")}
              />
            </Field>
          </div>

          {error ? <InlineError error={error} /> : null}
          {progress ? <Notice tone="info">{progress}</Notice> : null}

          {preview ? (
            <div className="flex flex-col gap-3 rounded-[5px] border border-line bg-surface-sunken p-3">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone="accent">{humanise(preview.shape)}</Badge>
                <Badge tone="neutral">{grainLabel(preview.grain)}</Badge>
                <Badge tone="positive">{formatCount(preview.rows_accepted)} accepted</Badge>
                {preview.rows_rejected > 0 ? (
                  <Badge tone="caution">{formatCount(preview.rows_rejected)} rejected</Badge>
                ) : null}
                {preview.period_start ? (
                  <span className="text-2xs text-ink-subtle">
                    {formatDate(preview.period_start)} – {formatDate(preview.period_end)}
                  </span>
                ) : null}
              </div>

              {preview.notes.length > 0 ? (
                <ul className="list-disc space-y-0.5 pl-4 text-2xs text-ink-muted">
                  {preview.notes.map((note) => (
                    <li key={note}>{note}</li>
                  ))}
                </ul>
              ) : null}

              {preview.rows_rejected > 0 ? (
                <div>
                  <p className="text-2xs font-medium text-caution">Rejected rows</p>
                  <ul className="mt-1 space-y-0.5 text-2xs text-ink-muted">
                    {Object.entries(preview.rejections).map(([reason, count]) => (
                      <li key={reason}>
                        {humanise(reason)}: {formatCount(count)}
                      </li>
                    ))}
                  </ul>
                  {preview.rejection_samples.length > 0 ? (
                    <p className="mt-1 text-2xs text-ink-subtle">
                      First rejected row is line {preview.rejection_samples[0]!.line}.
                    </p>
                  ) : null}
                </div>
              ) : null}

              {preview.preview.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-2xs">
                    <caption className="sr-only">First rows that will be imported</caption>
                    <thead>
                      <tr className="text-left text-ink-subtle">
                        {Object.keys(preview.preview[0]!).map((column) => (
                          <th key={column} scope="col" className="px-2 py-1 font-medium">
                            {humanise(column)}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {preview.preview.slice(0, 5).map((row, index) => (
                        <tr key={index} className="border-t border-line">
                          {Object.values(row).map((value, cellIndex) => (
                            <td key={cellIndex} className="truncate px-2 py-1 text-ink">
                              {value === null ? "—" : String(value)}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}

              {needsPeriod ? (
                <Notice tone="warning">
                  This export has no dates. Enter the period start and end shown in Search Console,
                  then upload it again.
                </Notice>
              ) : null}

              <div className="flex items-center justify-end gap-2">
                <Button onClick={() => setPreview(null)}>Discard</Button>
                <Button
                  variant="primary"
                  onClick={applyImport}
                  loading={busy}
                  disabled={!can("editor") || !propertyId || needsPeriod}
                >
                  Apply import
                </Button>
              </div>
            </div>
          ) : null}
        </div>
      </Panel>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Panel>
          <PanelHeader title="Data coverage" description="What RankSEO holds, by source" />
          {coverageQuery.isLoading ? (
            <TableSkeleton rows={3} columns={3} />
          ) : (
            <>
              <DataTable
                caption="Data coverage by source"
                rows={coverageQuery.data?.daily ?? []}
                rowKey={(entry) => entry.source}
                columns={[
                  {
                    key: "source",
                    header: "Source",
                    render: (entry) => (
                      <span className="flex items-center gap-1.5">
                        <Badge tone={entry.has_data ? "positive" : "neutral"}>
                          {entry.has_data ? "Has data" : "Empty"}
                        </Badge>
                        <Cell muted>{humanise(entry.source)}</Cell>
                      </span>
                    ),
                  },
                  {
                    key: "range",
                    header: "Date range",
                    render: (entry) =>
                      entry.has_data ? (
                        <Cell muted>
                          {formatDate(entry.earliest_date)} – {formatDate(entry.latest_date)}
                        </Cell>
                      ) : (
                        <Cell muted>—</Cell>
                      ),
                  },
                  {
                    key: "final",
                    header: "Final through",
                    hideOnMobile: true,
                    render: (entry) => <Cell muted>{formatDate(entry.final_through_date)}</Cell>,
                  },
                ]}
              />
              {(coverageQuery.data?.aggregate_period ?? []).length > 0 ? (
                <div className="border-t border-line px-4 py-3">
                  <p className="text-2xs tracking-wide text-ink-subtle uppercase">
                    Aggregate-period exports
                  </p>
                  <ul className="mt-1.5 space-y-1 text-xs text-ink-muted">
                    {coverageQuery.data!.aggregate_period.map((entry) => (
                      <li key={`${entry.dimension}-${entry.period_start}`}>
                        {humanise(entry.dimension)}: {formatCount(entry.rows)} rows,{" "}
                        {formatDate(entry.period_start)} – {formatDate(entry.period_end)}
                        <span className="block text-2xs text-ink-subtle">{entry.note}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </>
          )}
        </Panel>

        <Panel>
          <PanelHeader title="Import history" />
          {importsQuery.isLoading ? (
            <TableSkeleton rows={3} columns={4} />
          ) : (importsQuery.data ?? []).length === 0 ? (
            <EmptyState title="No imports yet" description="Imports and syncs appear here with their row counts." />
          ) : (
            <DataTable
              caption="Import history"
              rows={importsQuery.data ?? []}
              rowKey={(record) => record.id}
              columns={[
                {
                  key: "when",
                  header: "When",
                  render: (record) => <Cell muted>{formatRelativeTime(record.created_at)}</Cell>,
                },
                {
                  key: "source",
                  header: "Source",
                  render: (record) => <Badge tone="neutral">{humanise(record.source)}</Badge>,
                },
                {
                  key: "grain",
                  header: "Grain",
                  hideOnMobile: true,
                  render: (record) => <Cell muted>{grainLabel(record.grain)}</Cell>,
                },
                {
                  key: "rows",
                  header: "Accepted",
                  align: "right",
                  render: (record) => formatCount(record.rows_accepted),
                },
                {
                  key: "status",
                  header: "Status",
                  align: "right",
                  render: (record) => (
                    <Badge
                      tone={
                        record.status === "succeeded"
                          ? "positive"
                          : record.status === "failed"
                            ? "negative"
                            : "accent"
                      }
                    >
                      {humanise(record.status)}
                    </Badge>
                  ),
                },
              ]}
            />
          )}
        </Panel>
      </div>
    </div>
  );
}
