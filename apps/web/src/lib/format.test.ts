import { describe, expect, it } from "vitest";

import {
  changeTone,
  formatCount,
  formatPointChange,
  formatPosition,
  formatRate,
  formatRelativeChange,
  formatScore,
  grainLabel,
  humanise,
  NO_DATA,
  opportunityTypeLabel,
  pathOf,
  sourceLabel,
  truncate,
} from "./format";

/**
 * The central display rule: absent data renders as an em dash, never as zero.
 * A real zero renders as "0". These tests pin that distinction.
 */
describe("missing data never renders as zero", () => {
  it.each([null, undefined, Number.NaN])("formatCount(%s) is an em dash", (value) => {
    expect(formatCount(value as number | null)).toBe(NO_DATA);
  });

  it("formatCount(0) is a real zero", () => {
    expect(formatCount(0)).toBe("0");
  });

  it.each([null, undefined])("formatRate(%s) is an em dash", (value) => {
    expect(formatRate(value as number | null)).toBe(NO_DATA);
  });

  it("formatRate(0) is 0.00%", () => {
    expect(formatRate(0)).toBe("0.00%");
  });

  it("formatPosition(null) is an em dash and 0 positions are impossible", () => {
    expect(formatPosition(null)).toBe(NO_DATA);
    expect(formatPosition(8.44)).toBe("8.4");
  });

  it("formatScore(null) is an em dash", () => {
    expect(formatScore(null)).toBe(NO_DATA);
    expect(formatScore(84.25)).toBe("84");
  });
});

describe("rate and change formatting", () => {
  it("renders a ratio as a percentage", () => {
    expect(formatRate(0.0342)).toBe("3.42%");
    expect(formatRate(0.5, 0)).toBe("50%");
  });

  it("renders a relative change with an explicit sign", () => {
    expect(formatRelativeChange(0.123)).toBe("+12.3%");
    expect(formatRelativeChange(-0.5)).toBe("-50.0%");
    expect(formatRelativeChange(0)).toBe("0.0%");
    expect(formatRelativeChange(null)).toBe(NO_DATA);
  });

  it("renders an absolute rate change in percentage points", () => {
    expect(formatPointChange(1.8)).toBe("+1.8pp");
    expect(formatPointChange(-2.25)).toBe("-2.3pp");
  });
});

describe("change tone", () => {
  it("treats growth as positive", () => {
    expect(changeTone(0.1)).toBe("positive");
    expect(changeTone(-0.1)).toBe("negative");
  });

  it("inverts the tone for average position, where lower is better", () => {
    expect(changeTone(-1.2, { inverted: true })).toBe("positive");
    expect(changeTone(1.2, { inverted: true })).toBe("negative");
  });

  it("treats no change and no data as neutral", () => {
    expect(changeTone(0)).toBe("neutral");
    expect(changeTone(null)).toBe("neutral");
    expect(changeTone(undefined)).toBe("neutral");
  });
});

describe("labels", () => {
  it("names each data source plainly", () => {
    expect(sourceLabel("gsc_api")).toBe("Search Console API");
    expect(sourceLabel("gsc_csv")).toBe("Search Console CSV import");
    expect(sourceLabel("fixture")).toBe("Synthetic demo data");
    expect(sourceLabel("live_crawl")).toBe("RankSEO crawl");
  });

  it("explains each grain, and never implies dailiness for a period export", () => {
    expect(grainLabel("page_query_daily")).toBe("per page and query, daily");
    expect(grainLabel("aggregate_period")).toBe("period totals (not daily)");
  });

  it("gives opportunity types readable names", () => {
    expect(opportunityTypeLabel("high_impressions_low_ctr")).toBe("Low CTR");
    expect(opportunityTypeLabel("potential_cannibalisation")).toBe("Cannibalisation");
    expect(opportunityTypeLabel("something_new")).toBe("Something new");
  });

  it("humanises snake_case", () => {
    expect(humanise("excluded_location")).toBe("Excluded location");
    expect(humanise(null)).toBe(NO_DATA);
  });
});

describe("url helpers", () => {
  it("reduces a URL to its path for table display", () => {
    expect(pathOf("https://example.com/uk/leeds?page=2")).toBe("/uk/leeds?page=2");
    expect(pathOf("https://example.com")).toBe("/");
    expect(pathOf(null)).toBe(NO_DATA);
  });

  it("passes through a value that is not a URL", () => {
    expect(pathOf("not a url")).toBe("not a url");
  });

  it("truncates long text with an ellipsis", () => {
    expect(truncate("abcdefghij", 5)).toBe("abcd…");
    expect(truncate("abc", 5)).toBe("abc");
    expect(truncate(null, 5)).toBe(NO_DATA);
  });
});
