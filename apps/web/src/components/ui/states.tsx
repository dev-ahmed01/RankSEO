"use client";

import type { ReactNode } from "react";

import { ApiError } from "@/lib/api";
import { Button, Panel, cx } from "./primitives";

/* ----------------------------------------------------------------- loading */
export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("skeleton", className)} aria-hidden="true" />;
}

export function TableSkeleton({ rows = 6, columns = 5 }: { rows?: number; columns?: number }) {
  return (
    <div className="p-4" role="status" aria-live="polite">
      <span className="sr-only">Loading…</span>
      <div className="flex flex-col gap-2">
        {Array.from({ length: rows }).map((_, rowIndex) => (
          <div key={rowIndex} className="flex gap-3">
            {Array.from({ length: columns }).map((_, columnIndex) => (
              <Skeleton
                key={columnIndex}
                className={cx("h-5", columnIndex === 0 ? "flex-[2]" : "flex-1")}
              />
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

export function CardsSkeleton({ count = 4 }: { count?: number }) {
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4" role="status" aria-live="polite">
      <span className="sr-only">Loading…</span>
      {Array.from({ length: count }).map((_, index) => (
        <Panel key={index} className="p-4">
          <Skeleton className="h-3 w-24" />
          <Skeleton className="mt-3 h-7 w-20" />
          <Skeleton className="mt-3 h-3 w-32" />
        </Panel>
      ))}
    </div>
  );
}

export function InlineSpinnerRow({ label }: { label: string }) {
  return (
    <div className="flex items-center gap-2 px-4 py-6 text-sm text-ink-muted" role="status">
      <Skeleton className="h-4 w-4 rounded-full" />
      {label}
    </div>
  );
}

/* ------------------------------------------------------------------- empty */
export function EmptyState({
  title,
  description,
  action,
  icon,
  className,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  icon?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cx("flex flex-col items-center gap-3 px-6 py-14 text-center", className)}>
      {icon ? <div className="text-ink-subtle">{icon}</div> : null}
      <div className="max-w-md">
        <h3 className="text-sm font-semibold text-ink">{title}</h3>
        {description ? <p className="mt-1 text-sm text-ink-muted">{description}</p> : null}
      </div>
      {action}
    </div>
  );
}

/* ------------------------------------------------------------------- error */
function describe(error: unknown): { title: string; message: string; hint: string | null; requestId: string | null } {
  if (error instanceof ApiError) {
    const titles: Record<number, string> = {
      401: "Your session has expired",
      403: "You do not have permission",
      404: "Not found",
      409: "That action is not available yet",
      422: "Those details are not valid",
      429: "Too many requests",
      500: "Something went wrong",
      502: "An upstream service is unavailable",
      503: "A service is not configured",
    };
    return {
      title: titles[error.status] ?? "Request failed",
      message: error.message,
      hint: error.hint,
      requestId: error.requestId,
    };
  }
  if (error instanceof Error) {
    return {
      title: "Could not reach the API",
      message: error.message || "The request failed before it reached RankSEO.",
      hint: "Check that the API is running and reachable, then retry.",
      requestId: null,
    };
  }
  return { title: "Request failed", message: String(error), hint: null, requestId: null };
}

export function ErrorState({
  error,
  onRetry,
  className,
}: {
  error: unknown;
  onRetry?: () => void;
  className?: string;
}) {
  const { title, message, hint, requestId } = describe(error);
  return (
    <div className={cx("flex flex-col items-start gap-3 px-4 py-8", className)} role="alert">
      <div>
        <h3 className="text-sm font-semibold text-negative">{title}</h3>
        <p className="mt-1 max-w-xl text-sm text-ink-muted">{message}</p>
        {hint ? <p className="mt-1 max-w-xl text-xs text-ink-subtle">{hint}</p> : null}
        {requestId ? (
          <p className="mt-2 font-mono text-2xs text-ink-subtle">Reference: {requestId}</p>
        ) : null}
      </div>
      {onRetry ? (
        <Button size="sm" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  );
}

export function InlineError({ error }: { error: unknown }) {
  const { message } = describe(error);
  return (
    <p role="alert" className="text-xs text-negative">
      {message}
    </p>
  );
}

/* ----------------------------------------------------------------- success */
export function Notice({
  tone = "info",
  title,
  children,
  onDismiss,
  className,
}: {
  tone?: "info" | "success" | "warning" | "danger";
  title?: ReactNode;
  children?: ReactNode;
  onDismiss?: () => void;
  className?: string;
}) {
  const tones = {
    info: "border-line bg-surface-sunken text-ink-muted",
    success: "border-positive/30 bg-positive-soft text-positive",
    warning: "border-caution/30 bg-caution-soft text-caution",
    danger: "border-negative/30 bg-negative-soft text-negative",
  } as const;
  return (
    <div
      className={cx("flex items-start gap-3 rounded-[5px] border px-3 py-2 text-xs", tones[tone], className)}
      role={tone === "danger" ? "alert" : "status"}
    >
      <div className="min-w-0 flex-1">
        {title ? <p className="font-medium">{title}</p> : null}
        {children ? <div className={title ? "mt-0.5" : undefined}>{children}</div> : null}
      </div>
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          className="shrink-0 text-current opacity-60 hover:opacity-100"
          aria-label="Dismiss"
        >
          ×
        </button>
      ) : null}
    </div>
  );
}
