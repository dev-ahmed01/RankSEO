"use client";

import type { ReactNode } from "react";

import { Button, cx } from "./primitives";

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** Field name the API accepts for `?sort=`; omit to make the column unsortable. */
  sortKey?: string;
  align?: "left" | "right";
  width?: string;
  render: (row: T) => ReactNode;
  /** Hide below the `sm` breakpoint to keep tables readable on a phone. */
  hideOnMobile?: boolean;
  srHeader?: string;
}

export interface SortState {
  sort: string | null;
  order: "asc" | "desc";
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  sort,
  onSortChange,
  onRowClick,
  selectedKeys,
  onToggleRow,
  onToggleAll,
  caption,
  emptyState,
  className,
}: {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  sort?: SortState;
  onSortChange?: (next: SortState) => void;
  onRowClick?: (row: T) => void;
  selectedKeys?: Set<string>;
  onToggleRow?: (key: string) => void;
  onToggleAll?: (checked: boolean) => void;
  caption: string;
  emptyState?: ReactNode;
  className?: string;
}) {
  const selectable = Boolean(onToggleRow);
  const allSelected = selectable && rows.length > 0 && rows.every((row) => selectedKeys?.has(rowKey(row)));

  if (rows.length === 0 && emptyState) {
    return <>{emptyState}</>;
  }

  function handleSort(column: Column<T>) {
    if (!column.sortKey || !onSortChange) return;
    const isActive = sort?.sort === column.sortKey;
    onSortChange({
      sort: column.sortKey,
      order: isActive && sort?.order === "desc" ? "asc" : "desc",
    });
  }

  return (
    <div className={cx("w-full overflow-x-auto", className)}>
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="border-b border-line bg-surface-sunken/60">
            {selectable ? (
              <th scope="col" className="w-9 px-3 py-2">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 cursor-pointer accent-[var(--accent)]"
                  checked={allSelected}
                  onChange={(event) => onToggleAll?.(event.target.checked)}
                  aria-label={allSelected ? "Clear selection" : "Select all rows on this page"}
                />
              </th>
            ) : null}
            {columns.map((column) => {
              const isActive = sort?.sort === column.sortKey;
              return (
                <th
                  key={column.key}
                  scope="col"
                  style={column.width ? { width: column.width } : undefined}
                  aria-sort={
                    isActive ? (sort?.order === "asc" ? "ascending" : "descending") : undefined
                  }
                  className={cx(
                    "px-3 py-2 text-2xs font-semibold tracking-wide text-ink-subtle uppercase",
                    column.align === "right" ? "text-right" : "text-left",
                    column.hideOnMobile && "hidden sm:table-cell",
                  )}
                >
                  {column.sortKey && onSortChange ? (
                    <button
                      type="button"
                      onClick={() => handleSort(column)}
                      className={cx(
                        "inline-flex items-center gap-1 rounded-[3px] hover:text-ink",
                        column.align === "right" && "flex-row-reverse",
                        isActive && "text-ink",
                      )}
                    >
                      {column.header}
                      <span aria-hidden="true" className="text-[9px] leading-none">
                        {isActive ? (sort?.order === "asc" ? "▲" : "▼") : "↕"}
                      </span>
                    </button>
                  ) : (
                    <>
                      {column.header}
                      {column.srHeader ? <span className="sr-only">{column.srHeader}</span> : null}
                    </>
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const key = rowKey(row);
            const isSelected = selectedKeys?.has(key) ?? false;
            return (
              <tr
                key={key}
                className={cx(
                  "border-b border-line last:border-0",
                  onRowClick && "cursor-pointer",
                  isSelected ? "bg-accent-soft/50" : "hover:bg-hover",
                )}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                onKeyDown={
                  onRowClick
                    ? (event) => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          onRowClick(row);
                        }
                      }
                    : undefined
                }
                tabIndex={onRowClick ? 0 : undefined}
              >
                {selectable ? (
                  <td className="px-3 py-2" onClick={(event) => event.stopPropagation()}>
                    <input
                      type="checkbox"
                      className="h-3.5 w-3.5 cursor-pointer accent-[var(--accent)]"
                      checked={isSelected}
                      onChange={() => onToggleRow?.(key)}
                      aria-label={`Select row ${key}`}
                    />
                  </td>
                ) : null}
                {columns.map((column) => (
                  <td
                    key={column.key}
                    className={cx(
                      "px-3 py-2 align-middle text-ink",
                      column.align === "right" ? "text-right" : "text-left",
                      column.hideOnMobile && "hidden sm:table-cell",
                    )}
                  >
                    {column.render(row)}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Pagination({
  total,
  limit,
  offset,
  onOffsetChange,
  label = "rows",
}: {
  total: number;
  limit: number;
  offset: number;
  onOffsetChange: (offset: number) => void;
  label?: string;
}) {
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + limit, total);
  const canPrevious = offset > 0;
  const canNext = offset + limit < total;

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-2.5">
      <p className="text-xs text-ink-muted" aria-live="polite">
        {total === 0 ? `No ${label}` : `${from}–${to} of ${total.toLocaleString("en-GB")} ${label}`}
      </p>
      <div className="flex items-center gap-1.5">
        <Button
          size="sm"
          disabled={!canPrevious}
          onClick={() => onOffsetChange(Math.max(0, offset - limit))}
        >
          Previous
        </Button>
        <Button size="sm" disabled={!canNext} onClick={() => onOffsetChange(offset + limit)}>
          Next
        </Button>
      </div>
    </div>
  );
}

/** A value that may be absent; renders an em dash rather than a misleading zero. */
export function Cell({
  children,
  muted,
  mono,
  title,
}: {
  children: ReactNode;
  muted?: boolean;
  mono?: boolean;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cx(muted && "text-ink-muted", mono && "font-mono text-xs")}
    >
      {children}
    </span>
  );
}
