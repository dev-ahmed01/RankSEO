"use client";

import {
  changeTone,
  formatCount,
  formatPointChange,
  formatPositionChange,
  formatRate,
  formatRelativeChange,
  NO_DATA,
} from "@/lib/format";
import type { OverviewCard } from "@/lib/types";
import { Panel, cx } from "./ui/primitives";

function renderValue(card: OverviewCard): string {
  if (card.value === null || card.value === undefined) return NO_DATA;
  if (card.unit === "ratio") return formatRate(card.value);
  if (card.key === "avg_position") return card.value.toFixed(1);
  return formatCount(card.value);
}

function renderChange(card: OverviewCard): { text: string; tone: "positive" | "negative" | "neutral" } {
  if (card.change === null || card.change === undefined) {
    return { text: NO_DATA, tone: "neutral" };
  }
  if (card.change_unit === "percentage_points") {
    return { text: formatPointChange(card.change), tone: changeTone(card.change) };
  }
  if (card.change_unit === "absolute") {
    // Average position: a smaller number is better.
    return { text: formatPositionChange(card.change), tone: changeTone(card.change, { inverted: true }) };
  }
  return { text: formatRelativeChange(card.change), tone: changeTone(card.change) };
}

const TONE_CLASS = {
  positive: "text-positive",
  negative: "text-negative",
  neutral: "text-ink-subtle",
} as const;

export function MetricCard({ card }: { card: OverviewCard }) {
  const change = renderChange(card);
  const hasValue = card.value !== null && card.value !== undefined;

  return (
    <Panel className="flex flex-col gap-2 p-4">
      <p className="text-xs font-medium text-ink-muted">{card.label}</p>
      <p className={cx("text-2xl leading-none font-semibold", hasValue ? "text-ink" : "text-ink-subtle")}>
        {renderValue(card)}
      </p>
      <div className="flex items-baseline gap-1.5">
        <span className={cx("text-xs font-medium", TONE_CLASS[change.tone])}>{change.text}</span>
        <span className="text-2xs text-ink-subtle">vs previous period</span>
      </div>
      {card.note ? <p className="text-2xs text-ink-subtle">{card.note}</p> : null}
      {!hasValue ? (
        <p className="text-2xs text-caution">
          No data for this period. Shown as &ldquo;no data&rdquo;, not as zero.
        </p>
      ) : null}
    </Panel>
  );
}

export function StatTile({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: "neutral" | "positive" | "negative" | "caution";
}) {
  const tones = {
    neutral: "text-ink",
    positive: "text-positive",
    negative: "text-negative",
    caution: "text-caution",
  } as const;
  return (
    <div className="flex flex-col gap-1 px-4 py-3">
      <p className="text-2xs tracking-wide text-ink-subtle uppercase">{label}</p>
      <p className={cx("text-lg font-semibold", tones[tone])}>{value}</p>
      {hint ? <p className="text-2xs text-ink-subtle">{hint}</p> : null}
    </div>
  );
}
