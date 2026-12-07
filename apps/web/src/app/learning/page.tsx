"use client";

import { useState } from "react";
import useSWR from "swr";

import { useApp } from "@/components/app-context";
import { PageHeader } from "@/components/shell";
import { Badge, Panel, PanelHeader } from "@/components/ui/primitives";
import { EmptyState, ErrorState, TableSkeleton } from "@/components/ui/states";
import { Cell, DataTable } from "@/components/ui/table";
import { fetcher } from "@/lib/api";
import { formatRelativeTime, humanise, strategyLabel } from "@/lib/format";
import type { LearningRecord } from "@/lib/types";

export default function LearningIntelligencePage() {
  const { activeSite } = useApp();
  const [dimension, setDimension] = useState<"strategy" | "page_category">("strategy");

  if (!activeSite) {
    return (
      <>
        <PageHeader title="Learning Intelligence" />
        <EmptyState title="Select a website" description="Choose a website from the switcher to view what this site's own experiment history has shown." />
      </>
    );
  }

  const { data, error, isLoading, mutate } = useSWR<LearningRecord[]>(
    `/sites/${activeSite.id}/learning`,
    (p: string) => fetcher<LearningRecord[]>(p),
  );
  const rows = (data ?? []).filter((r) => r.dimension_type === dimension);

  return (
    <>
      <PageHeader
        title="Learning Intelligence"
        description="This site's own concluded experiment outcomes, tallied by strategy and by page category. Never shared with, or drawn from, any other tenant, and never a prediction — only a record of what has actually happened here so far."
      />
      <div className="flex gap-1 border-b border-line px-1">
        {([
          ["strategy", "By strategy"],
          ["page_category", "By page category"],
        ] as const).map(([value, label]) => (
          <button
            key={value}
            type="button"
            onClick={() => setDimension(value)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium transition-colors ${
              dimension === value ? "border-accent text-ink" : "border-transparent text-ink-muted hover:text-ink"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {isLoading ? (
        <TableSkeleton rows={6} columns={6} />
      ) : error ? (
        <ErrorState error={error} onRetry={() => mutate()} />
      ) : rows.length === 0 ? (
        <EmptyState
          title="No concluded experiments yet"
          description="Once experiments on this site reach a real decision (improved, declined, no meaningful difference, or compromised), this site's own preferences will build up here — starting from a neutral default, never a guess."
        />
      ) : (
        <Panel className="mt-4">
          <PanelHeader title={dimension === "strategy" ? "By generation strategy" : "By page category"} />
          <DataTable
            caption="Learning records"
            rows={rows}
            rowKey={(row) => row.id}
            columns={[
              {
                key: "key",
                header: dimension === "strategy" ? "Strategy" : "Page category",
                render: (row) => <Cell>{dimension === "strategy" ? strategyLabel(row.dimension_key) : humanise(row.dimension_key)}</Cell>,
              },
              { key: "improved", header: "Improved", render: (row) => <Cell mono>{row.improved_count}</Cell> },
              { key: "declined", header: "Declined", render: (row) => <Cell mono>{row.declined_count}</Cell> },
              { key: "no_effect", header: "No effect", render: (row) => <Cell mono>{row.no_effect_count}</Cell>, hideOnMobile: true },
              { key: "compromised", header: "Compromised", render: (row) => <Cell mono>{row.compromised_count}</Cell>, hideOnMobile: true },
              {
                key: "preference",
                header: "Preference score",
                render: (row) => (
                  <Cell mono title="(improved − declined) / total; 0 when there is no history yet">
                    {row.preference_score > 0 ? "+" : ""}{row.preference_score.toFixed(2)}
                  </Cell>
                ),
              },
              {
                key: "confidence",
                header: "Confidence",
                render: (row) => (
                  <Badge tone={row.confidence === "high" ? "positive" : row.confidence === "medium" ? "accent" : row.confidence === "low" ? "caution" : "neutral"}>
                    {humanise(row.confidence)}
                  </Badge>
                ),
              },
              { key: "updated", header: "Updated", render: (row) => <Cell muted>{formatRelativeTime(row.updated_at)}</Cell>, hideOnMobile: true },
            ]}
          />
        </Panel>
      )}
    </>
  );
}
