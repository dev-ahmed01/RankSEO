"use client";

import { useId, useMemo, useState } from "react";

import { formatCount, formatRate, formatShortDate, NO_DATA } from "@/lib/format";
import type { TimeseriesPoint } from "@/lib/types";
import { cx } from "./ui/primitives";

/**
 * Charts are hand-drawn inline SVG: no chart library, no gradients, one accent
 * colour. Every chart is accompanied by a screen-reader table of the same data
 * and a caption naming the source and period, so no chart can appear without
 * labelled data behind it.
 */

const ACCENT = "var(--accent)";
const MUTED = "var(--ink-subtle)";

interface Series {
  key: "clicks" | "impressions";
  label: string;
  values: (number | null)[];
}

export function TrendChart({
  points,
  metric,
  caption,
  height = 180,
  highlightFrom,
}: {
  points: TimeseriesPoint[];
  metric: "clicks" | "impressions" | "ctr" | "avg_position";
  caption: string;
  height?: number;
  /** Dates before this are drawn as the prior window. */
  highlightFrom?: string | null;
}) {
  const titleId = useId();
  const [hover, setHover] = useState<number | null>(null);

  const config = {
    clicks: { label: "Clicks", format: (v: number | null) => formatCount(v) },
    impressions: { label: "Impressions", format: (v: number | null) => formatCount(v) },
    ctr: { label: "CTR", format: (v: number | null) => formatRate(v) },
    avg_position: { label: "Average position", format: (v: number | null) => (v === null ? NO_DATA : v.toFixed(1)) },
  }[metric];

  const values = points.map((point) => point[metric]);
  const numeric = values.filter((value): value is number => value !== null);
  const inverted = metric === "avg_position";

  const geometry = useMemo(() => {
    if (points.length === 0 || numeric.length === 0) return null;
    const width = 760;
    const padLeft = 8;
    const padRight = 8;
    const padTop = 10;
    const padBottom = 22;
    const innerWidth = width - padLeft - padRight;
    const innerHeight = height - padTop - padBottom;

    const max = Math.max(...numeric);
    const min = Math.min(...numeric);
    const top = inverted ? Math.max(1, min * 0.8) : Math.max(max * 1.08, 1);
    const bottom = inverted ? max * 1.1 : 0;
    const span = Math.abs(top - bottom) || 1;

    const step = points.length > 1 ? innerWidth / (points.length - 1) : 0;
    const coords = points.map((point, index) => {
      const value = point[metric];
      const x = padLeft + step * index;
      if (value === null) return { x, y: null, point };
      const ratio = (value - bottom) / span;
      const y = padTop + innerHeight - (inverted ? 1 - ratio : ratio) * innerHeight;
      return { x, y, point };
    });
    return { width, height, padLeft, padBottom, innerHeight, padTop, coords, step };
  }, [points, numeric, metric, height, inverted]);

  if (!geometry) {
    return (
      <figure className="px-4 py-10">
        <figcaption className="text-xs text-ink-subtle">{caption}</figcaption>
        <p className="mt-2 text-sm text-ink-muted">
          No data for this period yet. This chart stays empty rather than showing a placeholder shape.
        </p>
      </figure>
    );
  }

  const linePoints = geometry.coords.filter((coord) => coord.y !== null);
  const path = linePoints
    .map((coord, index) => `${index === 0 ? "M" : "L"}${coord.x.toFixed(1)} ${coord.y!.toFixed(1)}`)
    .join(" ");
  const areaPath =
    linePoints.length > 1
      ? `${path} L${linePoints[linePoints.length - 1]!.x.toFixed(1)} ${(
          geometry.padTop + geometry.innerHeight
        ).toFixed(1)} L${linePoints[0]!.x.toFixed(1)} ${(geometry.padTop + geometry.innerHeight).toFixed(1)} Z`
      : "";

  const boundaryIndex = highlightFrom
    ? points.findIndex((point) => point.date >= highlightFrom)
    : -1;
  const boundaryX = boundaryIndex > 0 ? geometry.coords[boundaryIndex]?.x : undefined;
  const active = hover === null ? null : geometry.coords[hover];

  return (
    <figure className="relative">
      <svg
        viewBox={`0 0 ${geometry.width} ${geometry.height}`}
        className="w-full"
        style={{ height }}
        role="img"
        aria-labelledby={titleId}
        preserveAspectRatio="none"
        onMouseLeave={() => setHover(null)}
      >
        <title id={titleId}>{`${config.label} over time. ${caption}`}</title>
        {/* Horizontal guides */}
        {[0, 0.5, 1].map((ratio) => (
          <line
            key={ratio}
            x1={geometry.padLeft}
            x2={geometry.width - geometry.padLeft}
            y1={geometry.padTop + geometry.innerHeight * ratio}
            y2={geometry.padTop + geometry.innerHeight * ratio}
            stroke="var(--line)"
            strokeWidth="1"
          />
        ))}
        {boundaryX !== undefined ? (
          <g>
            <line
              x1={boundaryX}
              x2={boundaryX}
              y1={geometry.padTop}
              y2={geometry.padTop + geometry.innerHeight}
              stroke={MUTED}
              strokeDasharray="3 3"
              strokeWidth="1"
            />
            <text x={boundaryX + 4} y={geometry.padTop + 9} fontSize="9" fill={MUTED}>
              current window
            </text>
          </g>
        ) : null}
        {areaPath ? <path d={areaPath} fill={ACCENT} fillOpacity="0.07" /> : null}
        <path d={path} fill="none" stroke={ACCENT} strokeWidth="1.75" strokeLinejoin="round" />
        {/* Incomplete days are drawn hollow so they are never read as a drop. */}
        {geometry.coords.map((coord, index) =>
          coord.y === null ? null : (
            <circle
              key={index}
              cx={coord.x}
              cy={coord.y}
              r={hover === index ? 3.5 : coord.point.is_final ? 0 : 2.5}
              fill={coord.point.is_final ? ACCENT : "var(--surface)"}
              stroke={ACCENT}
              strokeWidth={coord.point.is_final ? 0 : 1.25}
            />
          ),
        )}
        {/* Invisible hit areas for hover */}
        {geometry.coords.map((coord, index) => (
          <rect
            key={`hit-${index}`}
            x={coord.x - geometry.step / 2}
            y={0}
            width={Math.max(geometry.step, 4)}
            height={geometry.height}
            fill="transparent"
            onMouseEnter={() => setHover(index)}
          />
        ))}
        <text x={geometry.padLeft} y={geometry.height - 6} fontSize="9" fill={MUTED}>
          {formatShortDate(points[0]?.date)}
        </text>
        <text
          x={geometry.width - geometry.padLeft}
          y={geometry.height - 6}
          fontSize="9"
          fill={MUTED}
          textAnchor="end"
        >
          {formatShortDate(points[points.length - 1]?.date)}
        </text>
      </svg>

      {active && active.y !== null ? (
        <div
          className="pointer-events-none absolute -translate-x-1/2 -translate-y-full rounded-[5px] border border-line-strong bg-surface px-2 py-1 text-2xs shadow-pop"
          style={{ left: `${(active.x / geometry.width) * 100}%`, top: `${active.y - 6}px` }}
        >
          <span className="font-medium text-ink">{config.format(active.point[metric])}</span>
          <span className="ml-1.5 text-ink-subtle">{formatShortDate(active.point.date)}</span>
          {!active.point.is_final ? (
            <span className="ml-1.5 text-caution">incomplete</span>
          ) : null}
        </div>
      ) : null}

      <figcaption className="px-4 pb-3 text-2xs text-ink-subtle">{caption}</figcaption>

      <table className="sr-only">
        <caption>{`${config.label}: ${caption}`}</caption>
        <thead>
          <tr>
            <th scope="col">Date</th>
            <th scope="col">{config.label}</th>
            <th scope="col">Data state</th>
          </tr>
        </thead>
        <tbody>
          {points.map((point) => (
            <tr key={point.date}>
              <th scope="row">{point.date}</th>
              <td>{config.format(point[metric])}</td>
              <td>{point.is_final ? "final" : "incomplete"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}

/** Two-series bar comparison, used for clicks vs impressions on the overview. */
export function DualTrend({
  points,
  caption,
  height = 170,
}: {
  points: TimeseriesPoint[];
  caption: string;
  height?: number;
}) {
  const titleId = useId();
  const series: Series[] = [
    { key: "impressions", label: "Impressions", values: points.map((p) => p.impressions) },
    { key: "clicks", label: "Clicks", values: points.map((p) => p.clicks) },
  ];
  const maxImpressions = Math.max(1, ...points.map((p) => p.impressions));

  if (points.length === 0) {
    return (
      <figure className="px-4 py-10">
        <figcaption className="text-xs text-ink-subtle">{caption}</figcaption>
        <p className="mt-2 text-sm text-ink-muted">No data for this period yet.</p>
      </figure>
    );
  }

  const width = 760;
  const gap = 1.5;
  const barWidth = Math.max(1.5, (width - gap * points.length) / points.length);

  return (
    <figure>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full"
        style={{ height }}
        role="img"
        aria-labelledby={titleId}
        preserveAspectRatio="none"
      >
        <title id={titleId}>{`Impressions and clicks per day. ${caption}`}</title>
        {points.map((point, index) => {
          const x = index * (barWidth + gap);
          const impressionHeight = (point.impressions / maxImpressions) * (height - 18);
          const clickHeight = (point.clicks / maxImpressions) * (height - 18);
          return (
            <g key={point.date}>
              <rect
                x={x}
                y={height - 18 - impressionHeight}
                width={barWidth}
                height={Math.max(impressionHeight, 0.5)}
                fill={ACCENT}
                fillOpacity={point.is_final ? 0.22 : 0.1}
                rx="1"
              />
              <rect
                x={x}
                y={height - 18 - clickHeight}
                width={barWidth}
                height={Math.max(clickHeight, point.clicks > 0 ? 1 : 0)}
                fill={ACCENT}
                fillOpacity={point.is_final ? 0.95 : 0.45}
                rx="1"
              />
            </g>
          );
        })}
        <line x1="0" x2={width} y1={height - 18} y2={height - 18} stroke="var(--line)" />
      </svg>
      <div className="flex flex-wrap items-center gap-4 px-4 pt-2">
        {series.map((item) => (
          <span key={item.key} className="flex items-center gap-1.5 text-2xs text-ink-muted">
            <span
              aria-hidden="true"
              className="h-2 w-2 rounded-[2px]"
              style={{
                backgroundColor: ACCENT,
                opacity: item.key === "clicks" ? 0.95 : 0.22,
              }}
            />
            {item.label}
          </span>
        ))}
        <span className="flex items-center gap-1.5 text-2xs text-ink-subtle">
          <span
            aria-hidden="true"
            className="h-2 w-2 rounded-[2px] border border-dashed"
            style={{ borderColor: ACCENT }}
          />
          Incomplete day
        </span>
      </div>
      <figcaption className="px-4 pt-1 pb-3 text-2xs text-ink-subtle">{caption}</figcaption>
      <table className="sr-only">
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Date</th>
            <th scope="col">Impressions</th>
            <th scope="col">Clicks</th>
            <th scope="col">Data state</th>
          </tr>
        </thead>
        <tbody>
          {points.map((point) => (
            <tr key={point.date}>
              <th scope="row">{point.date}</th>
              <td>{formatCount(point.impressions)}</td>
              <td>{formatCount(point.clicks)}</td>
              <td>{point.is_final ? "final" : "incomplete"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}

/** Horizontal weighted bars, used for the score breakdown. */
export function ContributionBars({
  items,
  caption,
}: {
  items: { label: string; value: number | null; weight: number; contribution: number | null; note?: string }[];
  caption: string;
}) {
  const maxContribution = Math.max(1, ...items.map((item) => item.contribution ?? 0));
  return (
    <figure className="flex flex-col gap-2.5">
      {items.map((item) => {
        const unavailable = item.value === null;
        return (
          <div key={item.label} className="flex flex-col gap-1">
            <div className="flex items-baseline justify-between gap-3 text-xs">
              <span className="text-ink">{item.label}</span>
              <span className={cx("font-mono", unavailable ? "text-ink-subtle" : "text-ink-muted")}>
                {unavailable ? "no data" : `${item.value!.toFixed(0)} × ${(item.weight * 100).toFixed(0)}%`}
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-sunken">
              <div
                className="h-full rounded-full"
                style={{
                  width: unavailable ? "0%" : `${((item.contribution ?? 0) / maxContribution) * 100}%`,
                  backgroundColor: ACCENT,
                }}
              />
            </div>
            {item.note ? <p className="text-2xs text-ink-subtle">{item.note}</p> : null}
          </div>
        );
      })}
      <figcaption className="text-2xs text-ink-subtle">{caption}</figcaption>
    </figure>
  );
}

/** Compact inline sparkline for table rows. */
export function Sparkline({ values, width = 64, height = 18 }: { values: number[]; width?: number; height?: number }) {
  if (values.length < 2) return <span className="text-ink-subtle">{NO_DATA}</span>;
  const max = Math.max(...values, 1);
  const step = width / (values.length - 1);
  const path = values
    .map((value, index) => `${index === 0 ? "M" : "L"}${(index * step).toFixed(1)} ${(height - (value / max) * height).toFixed(1)}`)
    .join(" ");
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      <path d={path} fill="none" stroke={ACCENT} strokeWidth="1.25" />
    </svg>
  );
}
