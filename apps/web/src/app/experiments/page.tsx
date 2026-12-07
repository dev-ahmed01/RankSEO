"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Button, Field, Input, Panel, PanelHeader, Select } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable, Pagination } from "@/components/ui/table";
import { api, buildQuery, fetcher } from "@/lib/api";
import { experimentDecisionTone, experimentStatusTone, formatRelativeTime, humanise, NO_DATA, pathOf } from "@/lib/format";
import type { Experiment, MetadataVersion, Paginated } from "@/lib/types";

const LIMIT = 50;

const EXPERIMENT_TYPES = ["title", "description", "combined", "keyword", "geo", "commercial_intent", "benefit_led"];

export default function ExperimentsPage() {
  const { activeSite, can, toast } = useApp();
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [createOpen, setCreateOpen] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Experiments" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view its experiments." />
      </>
    );
  }

  const query = buildQuery({ limit: LIMIT, offset, status: status || undefined });
  const { data, error, isLoading, mutate } = useSWR<Paginated<Experiment>>(
    `/sites/${activeSite.id}/experiments${query}`,
    (p: string) => fetcher<Paginated<Experiment>>(p),
    { revalidateOnFocus: false, keepPreviousData: true },
  );

  return (
    <>
      <PageHeader
        title="Experiments"
        description="A matched control group, or an observed before/after on the page alone, measures whether a published change actually helped — never a guarantee of a Google ranking outcome."
        actions={
          <Button variant="primary" disabled={!can("editor")} onClick={() => setCreateOpen(true)}>
            New experiment
          </Button>
        }
      />
      <div className="flex gap-1 border-b border-line px-1">
        {(
          [
            ["", "All"],
            ["measuring", "Measuring"],
            ["evaluated", "Evaluated"],
            ["concluded", "Concluded"],
            ["compromised", "Compromised"],
            ["cancelled", "Cancelled"],
          ] as const
        ).map(([value, label]) => (
          <button
            key={value}
            type="button"
            onClick={() => {
              setStatus(value);
              setOffset(0);
            }}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
              status === value ? "border-accent text-ink" : "border-transparent text-ink-muted hover:text-ink"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {isLoading ? (
        <TableSkeleton rows={8} columns={6} />
      ) : error ? (
        <ErrorState error={error} onRetry={() => mutate()} />
      ) : !data || data.items.length === 0 ? (
        <EmptyState
          title="No experiments yet"
          description="Start one from a published metadata version to measure whether it actually helped, with a statistically grounded decision rather than a guess."
        />
      ) : (
        <Panel className="mt-4">
          <DataTable
            caption="Experiments"
            rows={data.items}
            rowKey={(row) => row.id}
            columns={[
              { key: "page", header: "Page", render: (row) => <Cell title={row.page_url ?? undefined}>{pathOf(row.page_url)}</Cell> },
              { key: "type", header: "Type", render: (row) => <Cell muted>{humanise(row.experiment_type)}</Cell>, hideOnMobile: true },
              { key: "mode", header: "Mode", render: (row) => <Cell muted>{row.mode === "controlled_group" ? "Controlled group" : "Observational"}</Cell>, hideOnMobile: true },
              {
                key: "status",
                header: "Status",
                render: (row) => <Badge tone={experimentStatusTone(row.status)}>{humanise(row.status)}</Badge>,
              },
              {
                key: "decision",
                header: "Latest decision",
                render: (row) =>
                  row.latest_evaluation ? (
                    <Badge tone={experimentDecisionTone(row.latest_evaluation.decision)}>{humanise(row.latest_evaluation.decision)}</Badge>
                  ) : (
                    <Cell muted>{NO_DATA}</Cell>
                  ),
              },
              { key: "updated", header: "Updated", render: (row) => <Cell muted>{formatRelativeTime(row.updated_at)}</Cell> },
              {
                key: "open",
                header: "",
                render: (row) => (
                  <Button size="sm" onClick={() => setOpenId(row.id)}>
                    Open
                  </Button>
                ),
              },
            ]}
          />
          <Pagination total={data.meta.total} limit={LIMIT} offset={offset} onOffsetChange={setOffset} label="experiments" />
        </Panel>
      )}

      {createOpen ? (
        <CreateExperimentPanel
          siteId={activeSite.id}
          onCreated={() => {
            setCreateOpen(false);
            mutate();
          }}
          onClose={() => setCreateOpen(false)}
          toast={toast}
        />
      ) : null}

      {openId ? (
        <ExperimentDrawer
          siteId={activeSite.id}
          experimentId={openId}
          canEdit={can("editor")}
          onClose={() => setOpenId(null)}
          onChanged={() => mutate()}
          toast={toast}
        />
      ) : null}
    </>
  );
}

function CreateExperimentPanel({
  siteId, onCreated, onClose, toast,
}: {
  siteId: string;
  onCreated: () => void;
  onClose: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
}) {
  const versionsQuery = useSWR<Paginated<MetadataVersion>>(
    `/sites/${siteId}/publishing/versions${buildQuery({ limit: 100 })}`,
    (p: string) => fetcher<Paginated<MetadataVersion>>(p),
  );
  const [versionId, setVersionId] = useState("");
  const [experimentType, setExperimentType] = useState("title");
  const [mode, setMode] = useState<"single_page_observational" | "controlled_group">("single_page_observational");
  const [controlPageIds, setControlPageIds] = useState("");
  const [observationDays, setObservationDays] = useState(28);
  const [busy, setBusy] = useState(false);

  const versions = versionsQuery.data?.items ?? [];

  async function submit() {
    const version = versions.find((v) => v.id === versionId);
    if (!version) {
      toast({ tone: "error", title: "Choose a published version to measure." });
      return;
    }
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/experiments`, {
        page_id: version.page_id, metadata_version_id: version.id, experiment_type: experimentType, mode,
        control_page_ids: mode === "controlled_group" ? controlPageIds.split(",").map((s) => s.trim()).filter(Boolean) : [],
        observation_days: observationDays,
      });
      toast({ tone: "success", title: "Experiment created." });
      onCreated();
    } catch (err) {
      toast({ tone: "error", title: "Could not create experiment", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel className="mt-4">
      <PanelHeader title="New experiment" description="Measures one already-published metadata version against its own pre-publish baseline." actions={<Button size="sm" onClick={onClose}>Close</Button>} />
      <div className="grid gap-4 p-4 sm:grid-cols-2">
        <Field label="Published version to measure">
          <Select value={versionId} onChange={(e) => setVersionId(e.target.value)}>
            <option value="">Select a version…</option>
            {versions.map((v) => (
              <option key={v.id} value={v.id}>
                {pathOf(v.page_url)} — v{v.version_number}: {v.published_title}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Experiment type">
          <Select value={experimentType} onChange={(e) => setExperimentType(e.target.value)}>
            {EXPERIMENT_TYPES.map((t) => (
              <option key={t} value={t}>{humanise(t)}</option>
            ))}
          </Select>
        </Field>
        <Field label="Mode">
          <Select value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
            <option value="single_page_observational">Single-page observational</option>
            <option value="controlled_group">Controlled group</option>
          </Select>
        </Field>
        <Field label="Observation window (days)">
          <Input type="number" min={7} max={180} value={observationDays} onChange={(e) => setObservationDays(Number(e.target.value))} />
        </Field>
        {mode === "controlled_group" ? (
          <Field label="Control page IDs (comma-separated, never changed during the window)" hint="These pages must stay untouched for the whole observation window, or the experiment will be flagged compromised.">
            <Input value={controlPageIds} onChange={(e) => setControlPageIds(e.target.value)} placeholder="pg_abc123, pg_def456" />
          </Field>
        ) : null}
      </div>
      <div className="flex justify-end gap-2 border-t border-line px-4 py-3">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={submit}>
          Create experiment
        </Button>
      </div>
    </Panel>
  );
}

function ExperimentDrawer({
  siteId, experimentId, canEdit, onClose, onChanged, toast,
}: {
  siteId: string;
  experimentId: string;
  canEdit: boolean;
  onClose: () => void;
  onChanged: () => void;
  toast: (t: { tone: "success" | "error"; title: string; description?: string }) => void;
}) {
  const query = useSWR<Experiment>(`/sites/${siteId}/experiments/${experimentId}`, (p: string) => fetcher<Experiment>(p));
  const [busy, setBusy] = useState(false);

  async function evaluateNow() {
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/experiments/${experimentId}/evaluate`, {});
      toast({ tone: "success", title: "Evaluation complete." });
      query.mutate();
      onChanged();
    } catch (err) {
      toast({ tone: "error", title: "Evaluation failed", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  async function applyAction() {
    if (!query.data?.latest_evaluation) return;
    setBusy(true);
    try {
      await api.post(`/sites/${siteId}/experiments/${experimentId}/evaluations/${query.data.latest_evaluation.id}/apply`, {});
      toast({ tone: "success", title: "Action applied." });
      query.mutate();
      onChanged();
    } catch (err) {
      toast({ tone: "error", title: "Could not apply action", description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (!window.confirm("Cancel this experiment?")) return;
    await api.post(`/sites/${siteId}/experiments/${experimentId}/cancel`, {});
    query.mutate();
    onChanged();
  }

  const experiment = query.data;
  const evaluation = experiment?.latest_evaluation;

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-ink/20" onClick={onClose}>
      <div className="h-full w-full max-w-xl overflow-y-auto bg-surface shadow-xl" onClick={(e) => e.stopPropagation()}>
        <PanelHeader
          title={experiment ? pathOf(experiment.page_url) : "Experiment"}
          description={experiment ? `${humanise(experiment.experiment_type)} · ${experiment.mode === "controlled_group" ? "Controlled group" : "Observational"}` : undefined}
          actions={<Button size="sm" onClick={onClose}>Close</Button>}
        />
        {!experiment ? (
          <div className="p-4"><TableSkeleton rows={4} columns={1} /></div>
        ) : (
          <div className="space-y-4 p-4">
            <div className="flex items-center gap-2">
              <Badge tone={experimentStatusTone(experiment.status)}>{humanise(experiment.status)}</Badge>
              {experiment.consecutive_non_improved_count > 0 ? (
                <Badge tone="caution">{experiment.consecutive_non_improved_count} consecutive non-improved</Badge>
              ) : null}
            </div>

            <dl className="grid grid-cols-2 gap-2 text-sm">
              <dt className="text-ink-muted">Baseline window</dt>
              <dd className="text-right">{experiment.baseline_start} → {experiment.baseline_end}</dd>
              <dt className="text-ink-muted">Observation window</dt>
              <dd className="text-right">{experiment.observation_start} → {experiment.observation_end}</dd>
            </dl>

            {canEdit && experiment.status === "measuring" ? (
              <Button variant="primary" loading={busy} onClick={evaluateNow}>
                Evaluate now
              </Button>
            ) : null}

            {evaluation ? (
              <Panel>
                <PanelHeader title="Latest evaluation" description={formatRelativeTime(evaluation.created_at)} />
                <div className="space-y-3 p-4 text-sm">
                  <div className="flex items-center justify-between">
                    <Badge tone={experimentDecisionTone(evaluation.decision)}>{humanise(evaluation.decision)}</Badge>
                    <span className="text-xs text-ink-subtle">confidence: {evaluation.confidence}</span>
                  </div>
                  {evaluation.effect_size !== null ? (
                    <p className="text-ink-muted">
                      Effect size: {(evaluation.effect_size * 100).toFixed(2)} CTR points
                      {evaluation.z_score !== null ? ` (z = ${evaluation.z_score.toFixed(2)})` : ""}
                    </p>
                  ) : null}
                  {evaluation.contamination_flags.length > 0 ? (
                    <ul className="list-inside list-disc space-y-1 text-xs text-caution">
                      {evaluation.contamination_flags.map((flag) => (
                        <li key={flag}>{flag}</li>
                      ))}
                    </ul>
                  ) : null}
                  <p className="rounded-[5px] bg-surface-sunken px-2.5 py-2 text-xs text-ink-muted">{evaluation.action_note}</p>
                  <div className="flex items-center justify-between">
                    <span className="text-xs text-ink-subtle">
                      Proposed action: <strong className="text-ink">{evaluation.proposed_action ? humanise(evaluation.proposed_action) : NO_DATA}</strong>
                    </span>
                    {canEdit && evaluation.action_status === "pending" && evaluation.proposed_action && evaluation.proposed_action !== "extend" ? (
                      <Button size="sm" variant="primary" loading={busy} onClick={applyAction}>
                        Apply
                      </Button>
                    ) : (
                      <Badge tone={evaluation.action_status === "applied" ? "positive" : "neutral"}>{humanise(evaluation.action_status)}</Badge>
                    )}
                  </div>
                </div>
              </Panel>
            ) : (
              <p className="text-sm text-ink-subtle">No evaluation has run yet.</p>
            )}

            {canEdit && experiment.status !== "cancelled" && experiment.status !== "concluded" ? (
              <Button onClick={cancel}>Cancel experiment</Button>
            ) : null}
          </div>
        )}
      </div>
    </div>
  );
}
