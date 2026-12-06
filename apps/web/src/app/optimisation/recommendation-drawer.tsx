"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { ContributionBars } from "@/components/charts";
import { SerpPreviewPair } from "@/components/serp-preview";
import { Drawer } from "@/components/ui/overlay";
import { Badge, Button, Divider, Field, Textarea } from "@/components/ui/primitives";
import { ErrorState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { api, fetcher } from "@/lib/api";
import {
  formatCount,
  formatDate,
  formatPosition,
  formatRate,
  formatScore,
  humanise,
  NO_DATA,
  strategyLabel,
} from "@/lib/format";
import type { MetadataCandidate, OptimisationRecommendationDetail, RecommendationStatus } from "@/lib/types";

/** Mirrors `optimisation/recommendations.py::TRANSITIONS` exactly, so the UI
 * only ever offers an action the backend will actually accept. */
const TRANSITIONS: Record<string, RecommendationStatus[]> = {
  detected: ["candidate_generated", "failed"],
  candidate_generated: ["validated", "failed"],
  validated: ["under_review", "failed"],
  under_review: ["approved", "rejected", "cancelled"],
  approved: ["scheduled", "cancelled", "rejected"],
  scheduled: ["published", "cancelled", "failed"],
  published: ["measuring", "retained", "failed"],
  measuring: ["retained", "rollback"],
  rollback: ["superseded", "under_review"],
  rejected: ["under_review"],
  failed: ["under_review"],
  retained: [],
  cancelled: [],
  superseded: [],
};

const ACTION_LABELS: Record<string, string> = {
  approved: "Approve",
  rejected: "Reject",
  cancelled: "Cancel",
  scheduled: "Schedule",
  under_review: "Send back for review",
  published: "Mark published",
  measuring: "Start measuring",
  retained: "Retain",
  rollback: "Roll back",
  superseded: "Mark superseded",
  failed: "Mark failed",
};

const COMPONENT_LABELS: Record<string, string> = {
  business_relevance: "Business relevance",
  search_intent_alignment: "Search intent alignment",
  keyword_relevance: "Keyword relevance",
  readability: "Readability",
  verified_factual_accuracy: "Verified factual accuracy",
  uniqueness: "Uniqueness",
  search_display_suitability: "Search display suitability",
};

export function RecommendationDrawer({
  siteId,
  recommendationId,
  canEdit,
  onClose,
  onUpdated,
}: {
  siteId: string;
  recommendationId: string | null;
  canEdit: boolean;
  onClose: () => void;
  onUpdated: () => void;
}) {
  const key = recommendationId ? `/sites/${siteId}/optimisation/recommendations/${recommendationId}` : null;
  const { data, error, isLoading, mutate } = useSWR<OptimisationRecommendationDetail>(key, fetcher, {
    revalidateOnFocus: false,
  });
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  useEffect(() => {
    setNote("");
    setActionError(null);
    setSelectedId(null);
  }, [recommendationId]);

  async function changeStatus(status: RecommendationStatus) {
    if (!recommendationId) return;
    setBusy(status);
    setActionError(null);
    try {
      await api.patch(`/sites/${siteId}/optimisation/recommendations/${recommendationId}`, {
        status, note: note.trim() || null,
      });
      await mutate();
      onUpdated();
      setNote("");
    } catch (caught) {
      setActionError(caught);
    } finally {
      setBusy(null);
    }
  }

  async function selectCandidate(candidateId: string) {
    if (!recommendationId) return;
    setBusy("select");
    setActionError(null);
    try {
      await api.patch(`/sites/${siteId}/optimisation/recommendations/${recommendationId}`, {
        status: data!.recommendation.status, selected_candidate_id: candidateId,
      });
      await mutate();
      onUpdated();
    } catch (caught) {
      setActionError(caught);
    } finally {
      setBusy(null);
    }
  }

  const rec = data?.recommendation;
  const allowed = rec ? TRANSITIONS[rec.status] ?? [] : [];
  const displayed: MetadataCandidate | null =
    (selectedId && [data?.selected_candidate, ...(data?.alternative_candidates ?? [])].find((c) => c?.id === selectedId)) ||
    data?.selected_candidate ||
    null;
  const componentEntries = data?.selected_candidate
    ? Object.entries(data.selected_candidate.score_components?.components ?? {})
    : [];

  return (
    <Drawer
      open={Boolean(recommendationId)}
      onClose={onClose}
      title={rec ? `Metadata recommendation` : "Recommendation"}
      subtitle={
        rec ? (
          <span className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral">{humanise(rec.status)}</Badge>
            {rec.risk_assessment.level ? (
              <Badge tone={rec.risk_assessment.level === "high" ? "negative" : rec.risk_assessment.level === "medium" ? "caution" : "positive"}>
                {humanise(rec.risk_assessment.level)} risk
              </Badge>
            ) : null}
            <span className="font-mono text-2xs text-ink-subtle">{rec.page_path}</span>
          </span>
        ) : undefined
      }
      width="max-w-2xl"
      footer={
        rec ? (
          <div className="flex w-full flex-col gap-2">
            {actionError ? <InlineError error={actionError} /> : null}
            <div className="flex flex-wrap items-center justify-end gap-2">
              {allowed.length === 0 ? (
                <span className="text-xs text-ink-subtle">This recommendation is in a terminal state.</span>
              ) : null}
              {allowed.map((status) => (
                <Button
                  key={status}
                  size="sm"
                  variant={status === "approved" || status === "retained" ? "primary" : status === "rejected" || status === "rollback" || status === "cancelled" ? "danger" : "secondary"}
                  onClick={() => changeStatus(status)}
                  loading={busy === status}
                  disabled={!canEdit}
                  title={canEdit ? undefined : "Your role is read-only in this workspace"}
                >
                  {ACTION_LABELS[status] ?? humanise(status)}
                </Button>
              ))}
            </div>
          </div>
        ) : null
      }
    >
      {error ? (
        <ErrorState error={error} onRetry={() => mutate()} />
      ) : isLoading || !data || !rec ? (
        <TableSkeleton rows={8} columns={2} />
      ) : (
        <div className="flex flex-col gap-5 p-4">
          {/* --------------------------------------------------------- why */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Why this was recommended
            </h3>
            <p className="text-sm leading-5 text-ink">{rec.reason}</p>
            {rec.supporting_data?.window_start ? (
              <p className="mt-1 text-2xs text-ink-subtle">
                Evidence window {formatDate(rec.supporting_data.window_start as string)} –{" "}
                {formatDate(rec.supporting_data.window_end as string)}
              </p>
            ) : null}
          </section>

          {/* ------------------------------------------------------ preview */}
          {displayed ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Search result preview
              </h3>
              <SerpPreviewPair
                title={displayed.title}
                description={displayed.description}
                url={rec.page_url ?? "https://example.com"}
                titlePixelWidth={displayed.title_pixel_width_estimate}
                descriptionPixelWidth={displayed.description_pixel_width_estimate}
              />
            </section>
          ) : null}

          {/* ------------------------------------------------- existing vs new */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Existing vs proposed
            </h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="rounded-[5px] border border-line p-3">
                <p className="text-2xs text-ink-subtle">Existing title</p>
                <p className="mt-0.5 text-xs text-ink">{rec.existing_title || <span className="text-ink-subtle">Not set</span>}</p>
                <p className="mt-2 text-2xs text-ink-subtle">Existing description</p>
                <p className="mt-0.5 text-xs text-ink">{rec.existing_description || <span className="text-ink-subtle">Not set</span>}</p>
              </div>
              <div className="rounded-[5px] border border-accent/40 bg-accent-soft/30 p-3">
                <p className="text-2xs text-ink-subtle">Proposed title</p>
                <p className="mt-0.5 text-xs text-ink">{displayed?.title ?? NO_DATA}</p>
                <p className="mt-2 text-2xs text-ink-subtle">Proposed description</p>
                <p className="mt-0.5 text-xs text-ink">{displayed?.description ?? NO_DATA}</p>
              </div>
            </div>
          </section>

          {/* ---------------------------------------------------- quality */}
          {displayed ? (
            <section>
              <div className="mb-2 flex items-baseline justify-between gap-3">
                <h3 className="text-xs font-semibold tracking-wide text-ink-subtle uppercase">Quality score</h3>
                <span className="text-2xs text-ink-subtle">Rules {displayed.rule_version}</span>
              </div>
              {displayed.score === null ? (
                <Notice tone="warning">This candidate has no score — insufficient evidence to compute one.</Notice>
              ) : (
                <>
                  <div className="mb-3 flex items-baseline gap-3">
                    <span className="text-3xl leading-none font-semibold text-ink">{formatScore(displayed.score_display)}</span>
                    <span className="text-xs text-ink-muted">out of 100 · confidence {humanise(displayed.confidence)}</span>
                  </div>
                  <ContributionBars
                    items={componentEntries.map(([key, value]) => ({
                      label: COMPONENT_LABELS[key] ?? humanise(key),
                      value: value.value, weight: value.weight, contribution: value.contribution,
                      note: value.note || undefined,
                    }))}
                    caption="Each component is 0-100; a component with no data is dropped and the remaining weights renormalised."
                  />
                </>
              )}
              {displayed.warnings.length > 0 ? (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {displayed.warnings.map((warning) => (
                    <Badge key={warning} tone="caution" title={warning}>
                      {warning.length > 40 ? `${warning.slice(0, 40)}…` : warning}
                    </Badge>
                  ))}
                </div>
              ) : null}
            </section>
          ) : null}

          {/* ------------------------------------------------- alternatives */}
          {data.alternative_candidates.length > 0 ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Alternative candidates
              </h3>
              <ul className="flex flex-col gap-2">
                {[data.selected_candidate, ...data.alternative_candidates].filter(Boolean).map((candidate) => (
                  <li key={candidate!.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedId(candidate!.id)}
                      className={
                        "w-full rounded-[5px] border px-3 py-2 text-left text-xs " +
                        (candidate!.id === (selectedId ?? data.selected_candidate?.id)
                          ? "border-accent bg-accent-soft/40"
                          : "border-line hover:bg-hover")
                      }
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="font-medium text-ink">{strategyLabel(candidate!.strategy)}</span>
                        <span className="flex items-center gap-1.5">
                          <span className="text-ink-subtle">{formatScore(candidate!.score_display)}</span>
                          {candidate!.id === data.selected_candidate?.id ? <Badge tone="accent">Selected</Badge> : null}
                          {candidate!.hard_failures.length > 0 ? <Badge tone="negative">Failed validation</Badge> : null}
                        </span>
                      </span>
                      <span className="mt-1 block truncate text-ink-muted">{candidate!.title}</span>
                    </button>
                  </li>
                ))}
              </ul>
              {selectedId && selectedId !== data.selected_candidate?.id ? (
                <div className="mt-2 flex justify-end">
                  <Button
                    size="sm" variant="primary" onClick={() => selectCandidate(selectedId)}
                    loading={busy === "select"} disabled={!canEdit}
                  >
                    Use this candidate instead
                  </Button>
                </div>
              ) : null}
            </section>
          ) : null}

          {/* -------------------------------------------------------- page */}
          {data.profile ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Page intelligence profile
              </h3>
              <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-[5px] border border-line bg-line sm:grid-cols-4">
                <Measure label="Clicks 28d" value={formatCount(data.profile.clicks_28d)} />
                <Measure label="Impressions 28d" value={formatCount(data.profile.impressions_28d)} />
                <Measure label="CTR" value={formatRate(data.profile.ctr_28d)} />
                <Measure label="Position" value={formatPosition(data.profile.avg_position_28d)} />
              </dl>
              <div className="mt-2 flex flex-wrap gap-1.5">
                <Badge tone="neutral">{humanise(data.profile.page_category)}</Badge>
                {data.profile.primary_intent ? <Badge tone="accent">{humanise(data.profile.primary_intent)}</Badge> : null}
                {data.profile.evidence_through ? (
                  <span className="text-2xs text-ink-subtle">
                    Evidence through {formatDate(data.profile.evidence_through)}
                  </span>
                ) : null}
              </div>
            </section>
          ) : null}

          {/* ---------------------------------------------------------- history */}
          <Divider />
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Approval history
            </h3>
            <ul className="flex flex-col gap-1.5">
              {data.approvals.map((approval) => (
                <li key={approval.id} className="flex items-baseline justify-between gap-3 text-xs">
                  <span className="text-ink">
                    {humanise(approval.previous_status) || "—"} → {humanise(approval.new_status)}
                    {approval.note ? <span className="ml-1.5 text-ink-subtle">({approval.note})</span> : null}
                  </span>
                  <span className="shrink-0 text-2xs text-ink-subtle">{formatDate(approval.created_at)}</span>
                </li>
              ))}
            </ul>
            <Field label="Note for this action" htmlFor="rec-note" className="mt-3">
              <Textarea id="rec-note" value={note} onChange={(event) => setNote(event.target.value)} disabled={!canEdit} />
            </Field>
          </section>
        </div>
      )}
    </Drawer>
  );
}

function Measure({ label, value }: { label: string; value: string }) {
  return (
    <div className="bg-surface px-3 py-2.5">
      <dt className="text-2xs text-ink-subtle">{label}</dt>
      <dd className="mt-0.5 text-sm font-medium text-ink">{value}</dd>
    </div>
  );
}
