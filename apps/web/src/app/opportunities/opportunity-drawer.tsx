"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { ContributionBars } from "@/components/charts";
import { ProvenanceBar } from "@/components/provenance";
import { Drawer } from "@/components/ui/overlay";
import { Badge, Button, Divider, Field, Textarea } from "@/components/ui/primitives";
import { ErrorState, InlineError, Notice, TableSkeleton } from "@/components/ui/states";
import { api, fetcher } from "@/lib/api";
import {
  formatCount,
  formatDate,
  formatPosition,
  formatRate,
  formatRelativeChange,
  formatScore,
  humanise,
  NO_DATA,
  opportunityTypeLabel,
  pathOf,
} from "@/lib/format";
import type { OpportunityDetail, OpportunityStatus } from "@/lib/types";

const COMPONENT_LABELS: Record<string, string> = {
  demand: "Observed demand",
  relevance: "Business relevance",
  intent: "Commercial intent",
  opportunity: "Ranking / CTR headroom",
  trend: "Trend",
};

/** Allowed transitions, mirrored from the API so disabled actions are honest. */
const TRANSITIONS: Record<string, OpportunityStatus[]> = {
  new: ["reviewing", "accepted", "dismissed", "deferred"],
  reviewing: ["accepted", "dismissed", "deferred", "new"],
  deferred: ["reviewing", "accepted", "dismissed", "new"],
  accepted: ["reviewing", "dismissed", "deferred"],
  dismissed: ["reviewing", "new"],
};

export function OpportunityDrawer({
  siteId,
  opportunityId,
  canEdit,
  onClose,
  onUpdated,
}: {
  siteId: string;
  opportunityId: string | null;
  canEdit: boolean;
  onClose: () => void;
  onUpdated: () => void;
}) {
  const key = opportunityId ? `/sites/${siteId}/opportunities/${opportunityId}` : null;
  const { data, error, isLoading, mutate } = useSWR<OpportunityDetail>(key, fetcher, {
    revalidateOnFocus: false,
  });
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<OpportunityStatus | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);

  useEffect(() => {
    setNote("");
    setActionError(null);
  }, [opportunityId]);

  async function changeStatus(status: OpportunityStatus) {
    if (!opportunityId) return;
    setBusy(status);
    setActionError(null);
    try {
      await api.patch(`/sites/${siteId}/opportunities/${opportunityId}`, {
        status,
        note: note.trim() || null,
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

  const opportunity = data?.opportunity;
  const allowed = opportunity ? (TRANSITIONS[opportunity.status] ?? []) : [];
  const components = data?.score_components?.components ?? {};
  const componentItems = ["demand", "relevance", "intent", "opportunity", "trend"]
    .map((name) => components[name])
    .filter((item): item is NonNullable<typeof item> => Boolean(item))
    .map((item) => ({
      label: COMPONENT_LABELS[item.name] ?? humanise(item.name),
      value: item.value,
      weight: item.weight,
      contribution: item.contribution,
      note: item.note || undefined,
    }));

  return (
    <Drawer
      open={Boolean(opportunityId)}
      onClose={onClose}
      title={opportunity ? opportunity.title : "Opportunity"}
      subtitle={
        opportunity ? (
          <span className="flex flex-wrap items-center gap-1.5">
            <Badge tone={opportunity.kind === "diagnosis" ? "neutral" : "accent"}>
              {opportunityTypeLabel(opportunity.type)}
            </Badge>
            <Badge tone="neutral">{humanise(opportunity.status)}</Badge>
            {opportunity.requires_review ? <Badge tone="caution">Needs review</Badge> : null}
            {opportunity.is_provisional ? <Badge tone="caution">Provisional</Badge> : null}
          </span>
        ) : undefined
      }
      width="max-w-2xl"
      footer={
        opportunity ? (
          <div className="flex w-full flex-col gap-2">
            {actionError ? <InlineError error={actionError} /> : null}
            <div className="flex flex-wrap items-center justify-end gap-2">
              {(["reviewing", "accepted", "deferred", "dismissed"] as OpportunityStatus[]).map(
                (status) => {
                  const permitted = allowed.includes(status);
                  return (
                    <Button
                      key={status}
                      size="sm"
                      variant={status === "accepted" ? "primary" : status === "dismissed" ? "danger" : "secondary"}
                      onClick={() => changeStatus(status)}
                      loading={busy === status}
                      disabled={!canEdit || !permitted}
                      title={
                        !canEdit
                          ? "Your role is read-only in this workspace"
                          : permitted
                            ? undefined
                            : `Cannot move from ${opportunity.status} to ${status}`
                      }
                    >
                      {status === "reviewing"
                        ? "Mark reviewing"
                        : status === "accepted"
                          ? "Accept"
                          : status === "deferred"
                            ? "Defer"
                            : "Dismiss"}
                    </Button>
                  );
                },
              )}
            </div>
          </div>
        ) : null
      }
    >
      {error ? (
        <ErrorState error={error} onRetry={() => mutate()} />
      ) : isLoading || !data || !opportunity ? (
        <TableSkeleton rows={8} columns={2} />
      ) : (
        <div className="flex flex-col gap-5 p-4">
          <ProvenanceBar provenance={data.provenance} />

          {/* ------------------------------------------------ why it exists */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Why this opportunity exists
            </h3>
            <p className="text-sm leading-5 text-ink">{opportunity.explanation}</p>
            {opportunity.reason_codes.length > 0 ? (
              <div className="mt-2 flex flex-wrap gap-1">
                {opportunity.reason_codes.map((code) => (
                  <Badge key={code} tone="neutral">
                    {humanise(code)}
                  </Badge>
                ))}
              </div>
            ) : null}
          </section>

          {/* ------------------------------------------------ measurements */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Observed performance
            </h3>
            <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-[5px] border border-line bg-line sm:grid-cols-4">
              <Measure label="Impressions" value={formatCount(opportunity.impressions)} />
              <Measure label="Clicks" value={formatCount(opportunity.clicks)} />
              <Measure
                label="CTR"
                value={formatRate(opportunity.ctr)}
                hint={
                  opportunity.baseline_ctr !== null
                    ? `Site baseline ${formatRate(opportunity.baseline_ctr)} from ${formatCount(
                        opportunity.baseline_sample,
                      )} impressions`
                    : "No cohort baseline with a sufficient sample"
                }
              />
              <Measure
                label="Average position"
                value={formatPosition(opportunity.avg_position)}
                hint="Impression-weighted"
              />
            </dl>
            <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div className="rounded-[5px] border border-line p-3">
                <p className="text-2xs text-ink-subtle">Window-over-window impressions</p>
                <p className="mt-0.5 text-sm text-ink">
                  {formatRelativeChange(opportunity.trend_change_pct)}
                </p>
                <p className="mt-1 text-2xs text-ink-subtle">
                  {opportunity.window_start
                    ? `${formatDate(opportunity.window_start)} – ${formatDate(opportunity.window_end)}, compared with the preceding equal-length window.`
                    : "No complete comparison window."}
                </p>
              </div>
              <div className="rounded-[5px] border border-line p-3">
                <p className="text-2xs text-ink-subtle">Estimated click headroom</p>
                <p className="mt-0.5 text-sm text-ink">
                  {opportunity.incremental_clicks_estimate === null
                    ? NO_DATA
                    : `${formatCount(Math.round(opportunity.incremental_clicks_estimate))} clicks`}
                </p>
                <p className="mt-1 text-2xs text-ink-subtle">
                  impressions × max(0, baseline CTR − actual CTR). An estimate of headroom, not a
                  forecast and not a guarantee.
                </p>
              </div>
            </div>
          </section>

          {/* ------------------------------------------------- score */}
          <section>
            <div className="mb-2 flex items-baseline justify-between gap-3">
              <h3 className="text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Score breakdown
              </h3>
              <span className="text-2xs text-ink-subtle">
                Rules {data.score_components?.weights_version ?? opportunity.rule_version}
              </span>
            </div>
            {opportunity.score === null ? (
              <Notice tone="info">
                {String(data.score_components?.note ?? "")}
                {!data.score_components?.note
                  ? "This item has no data-driven score. Technical findings and review items are kept separate from measured search performance."
                  : null}
              </Notice>
            ) : (
              <>
                <div className="mb-3 flex items-baseline gap-3">
                  <span className="text-3xl leading-none font-semibold text-ink">
                    {formatScore(opportunity.score_display)}
                  </span>
                  <span className="text-xs text-ink-muted">
                    out of 100 · coverage{" "}
                    {data.score_components?.coverage !== undefined
                      ? `${Math.round((data.score_components.coverage ?? 0) * 100)}%`
                      : NO_DATA}{" "}
                    · confidence {humanise(opportunity.confidence)}
                  </span>
                </div>
                <ContributionBars
                  items={componentItems}
                  caption="Each component is normalised to 0–100 then multiplied by its weight. A component with no data is dropped and the remaining weights renormalised, so a missing signal is never treated as zero."
                />
                {data.score_components?.explanation ? (
                  <p className="mt-2 text-2xs text-ink-subtle">{data.score_components.explanation}</p>
                ) : null}
              </>
            )}
          </section>

          {/* -------------------------------------------- eligibility */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Business eligibility
            </h3>
            {opportunity.is_excluded ? (
              <Notice tone="danger" title="Blocked by a business exclusion">
                {opportunity.exclusion_reasons.map(humanise).join(", ")}
              </Notice>
            ) : opportunity.requires_review ? (
              <Notice tone="warning" title="Sent to review">
                The evidence linking this query to this page is incomplete, so RankSEO asks for a human
                decision rather than assuming relevance.
              </Notice>
            ) : (
              <Notice tone="success" title="Eligible">
                The target page is crawlable, plausibly indexable, and the query matches the verified
                business facts.
              </Notice>
            )}
            {(data.coverage?.eligibility_reasons as string[] | undefined)?.length ? (
              <ul className="mt-2 list-disc space-y-0.5 pl-4 text-2xs text-ink-muted">
                {(data.coverage.eligibility_reasons as string[]).map((reason) => (
                  <li key={reason}>{humanise(reason)}</li>
                ))}
              </ul>
            ) : null}
          </section>

          {/* ------------------------------------------ recommendation */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Recommended action
            </h3>
            <div className="rounded-[5px] border border-line bg-surface-sunken p-3">
              <Badge tone="accent">{humanise(opportunity.recommended_action)}</Badge>
              <p className="mt-2 text-xs leading-5 text-ink-muted">
                {opportunity.recommendation_detail}
              </p>
              <p className="mt-2 text-2xs text-ink-subtle">
                RankSEO makes no changes to your website in this batch. Accepting an opportunity records
                it for a later, explicitly authorised optimisation batch.
              </p>
            </div>
          </section>

          {/* --------------------------------------------- target page */}
          {data.page ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Target page
              </h3>
              <dl className="divide-y divide-line rounded-[5px] border border-line text-xs">
                <Row label="URL" value={<span className="font-mono break-all">{data.page.url}</span>} />
                <Row label="Title" value={data.page.title ?? "Not set"} />
                <Row label="Meta description" value={data.page.meta_description ?? "Not set"} />
                <Row label="H1" value={data.page.h1 ?? "Not set"} />
                <Row
                  label="Inferred indexable"
                  value={
                    data.page.inferred_indexable === null
                      ? "Unknown"
                      : data.page.inferred_indexable
                        ? "Yes"
                        : `No (${data.page.indexability_reasons.map(humanise).join(", ")})`
                  }
                />
                <Row
                  label="Google index status"
                  value={`${humanise(data.page.google_index_status)} — only set from an authoritative Google source`}
                />
              </dl>
            </section>
          ) : null}

          {/* ----------------------------------------------- cluster */}
          {data.cluster ? (
            <section>
              <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
                Query cluster
              </h3>
              <dl className="divide-y divide-line rounded-[5px] border border-line text-xs">
                <Row label="Label" value={data.cluster.label} />
                <Row
                  label="Intent"
                  value={`${humanise(data.cluster.intent)} (confidence ${(
                    data.cluster.intent_confidence * 100
                  ).toFixed(0)}%)`}
                />
                <Row
                  label="Branded"
                  value={
                    data.cluster.is_branded === null
                      ? "Unknown — no brand terms configured"
                      : data.cluster.is_branded
                        ? "Yes"
                        : "No"
                  }
                />
                <Row label="Queries in cluster" value={formatCount(data.cluster.query_count)} />
                {data.cluster.geo_terms.length > 0 ? (
                  <Row label="Geography" value={data.cluster.geo_terms.join(", ")} />
                ) : null}
                {data.cluster.service_terms.length > 0 ? (
                  <Row label="Services" value={data.cluster.service_terms.join(", ")} />
                ) : null}
              </dl>
            </section>
          ) : null}

          {/* ---------------------------------------------- evidence */}
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Stored evidence
            </h3>
            <ul className="flex flex-col gap-2">
              {data.evidence.map((item) => (
                <li key={item.id} className="rounded-[5px] border border-line p-3">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <span className="text-xs font-medium text-ink">{item.label}</span>
                    <span className="text-2xs text-ink-subtle">
                      {humanise(item.source)}
                      {item.observed_from
                        ? ` · ${formatDate(item.observed_from)} – ${formatDate(item.observed_to)}`
                        : ""}
                    </span>
                  </div>
                  <pre className="mt-1.5 max-h-40 overflow-auto rounded-[4px] bg-surface-sunken p-2 font-mono text-2xs leading-4 text-ink-muted">
                    {JSON.stringify(item.value, null, 2)}
                  </pre>
                </li>
              ))}
            </ul>
          </section>

          {/* ----------------------------------------------- review */}
          <Divider />
          <section>
            <h3 className="mb-2 text-xs font-semibold tracking-wide text-ink-subtle uppercase">
              Review
            </h3>
            {opportunity.status_note ? (
              <Notice tone="info" title={`Current status: ${humanise(opportunity.status)}`}>
                {opportunity.status_note}
                {opportunity.status_changed_at ? (
                  <span className="mt-0.5 block text-2xs opacity-80">
                    Changed {formatDate(opportunity.status_changed_at)}
                  </span>
                ) : null}
              </Notice>
            ) : null}
            {opportunity.reopen_count > 0 ? (
              <p className="mt-2 text-2xs text-ink-subtle">
                Re-opened {opportunity.reopen_count} time
                {opportunity.reopen_count === 1 ? "" : "s"} after materially stronger evidence appeared.
              </p>
            ) : null}
            <Field
              label="Note for the audit trail"
              htmlFor="status-note"
              className="mt-3"
              hint="Recorded with your name and the previous status, and kept permanently."
            >
              <Textarea
                id="status-note"
                value={note}
                onChange={(event) => setNote(event.target.value)}
                disabled={!canEdit}
                placeholder="Why are you accepting, deferring or dismissing this?"
              />
            </Field>
          </section>
        </div>
      )}
    </Drawer>
  );
}

function Measure({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="bg-surface px-3 py-2.5">
      <dt className="text-2xs text-ink-subtle">{label}</dt>
      <dd className="mt-0.5 text-sm font-medium text-ink">{value}</dd>
      {hint ? <p className="mt-0.5 text-2xs text-ink-subtle">{hint}</p> : null}
    </div>
  );
}

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 px-3 py-2 sm:flex-row sm:gap-4">
      <dt className="w-40 shrink-0 text-ink-muted">{label}</dt>
      <dd className="min-w-0 flex-1 text-ink">{value}</dd>
    </div>
  );
}

export function PagePathLabel({ url }: { url: string | null }) {
  return <span className="font-mono text-xs">{pathOf(url)}</span>;
}
