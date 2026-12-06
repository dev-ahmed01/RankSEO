"use client";

/**
 * An approximate, illustrative search-result preview. Google chooses what it
 * actually displays — the title, the snippet, and whether either is shown
 * at all — so this is never presented as a guarantee of the real result.
 * Pixel widths come from the same deterministic heuristic the backend scores
 * candidates against (see `optimisation/validation.py::estimate_pixel_width`);
 * it is not real font metrics.
 */

function clipToPixelWidth(text: string, estimatedWidth: number, budget: number): string {
  if (estimatedWidth <= budget) return text;
  const ratio = budget / estimatedWidth;
  const keep = Math.max(10, Math.floor(text.length * ratio) - 1);
  return `${text.slice(0, keep).trimEnd()}…`;
}

function SerpCard({
  title,
  description,
  url,
  titlePx,
  descriptionPx,
  variant,
}: {
  title: string;
  description: string;
  url: string;
  titlePx: number;
  descriptionPx: number;
  variant: "desktop" | "mobile";
}) {
  const titleBudget = variant === "desktop" ? 580 : 380;
  const descriptionBudget = variant === "desktop" ? 920 : 520;
  const clippedTitle = clipToPixelWidth(title, titlePx, titleBudget);
  const clippedDescription = clipToPixelWidth(description, descriptionPx, descriptionBudget);
  let host = url;
  let path = "";
  try {
    const parsed = new URL(url);
    host = parsed.hostname.replace(/^www\./, "");
    path = parsed.pathname === "/" ? "" : parsed.pathname;
  } catch {
    // leave url as-is for a non-URL placeholder
  }

  return (
    <div
      className="rounded-[6px] border border-line bg-surface p-3"
      style={{ maxWidth: variant === "desktop" ? "600px" : "360px", fontFamily: "arial, sans-serif" }}
    >
      <div className="flex items-center gap-1.5 text-xs text-ink">
        <span
          aria-hidden="true"
          className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-surface-sunken text-2xs text-ink-subtle"
        >
          {host.charAt(0).toUpperCase()}
        </span>
        <span className="truncate">
          {host}
          {path ? <span className="text-ink-subtle">{path}</span> : null}
        </span>
      </div>
      <p className="mt-1 truncate text-[1.1rem] leading-6 text-[#1a0dab] dark:text-[#8ab4f8]">
        {clippedTitle || <span className="text-ink-subtle italic">(no title)</span>}
      </p>
      <p className="mt-0.5 text-xs leading-5 text-[#4d5156] dark:text-ink-muted">
        {clippedDescription || <span className="italic">(no description)</span>}
      </p>
    </div>
  );
}

export function SerpPreviewPair({
  title,
  description,
  url,
  titlePixelWidth,
  descriptionPixelWidth,
}: {
  title: string;
  description: string;
  url: string;
  titlePixelWidth: number | null;
  descriptionPixelWidth: number | null;
}) {
  const titlePx = titlePixelWidth ?? title.length * 9.5;
  const descriptionPx = descriptionPixelWidth ?? description.length * 9.5;

  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <p className="mb-1.5 text-2xs font-medium tracking-wide text-ink-subtle uppercase">
            Desktop (approximate)
          </p>
          <SerpCard
            title={title} description={description} url={url}
            titlePx={titlePx} descriptionPx={descriptionPx} variant="desktop"
          />
        </div>
        <div>
          <p className="mb-1.5 text-2xs font-medium tracking-wide text-ink-subtle uppercase">
            Mobile (approximate)
          </p>
          <SerpCard
            title={title} description={description} url={url}
            titlePx={titlePx} descriptionPx={descriptionPx} variant="mobile"
          />
        </div>
      </div>
      <p className="text-2xs text-ink-subtle">
        Approximate only. Google chooses the title and snippet it actually displays — including
        whether to rewrite them — and this preview cannot predict that choice. Pixel widths are a
        deterministic character-width estimate, not real font metrics or a Google ranking rule.
      </p>
    </div>
  );
}
