import { describe, expect, it } from "vitest";

import type { DayUsage } from "@/lib/api/types";

import { budgetUse, fillDays, purposeLabel, routes, share, tokenSeries, totals } from "./usage";

function day(change: Partial<DayUsage>): DayUsage {
  return { day: "2026-11-30", requests: 0, errors: 0, cached: 0, input_tokens: 0, output_tokens: 0, ...change };
}

describe("fillDays", () => {
  const now = new Date("2026-11-30T15:00:00Z");

  it("fills the days without calls with zeros, oldest first", () => {
    const days = fillDays([day({ day: "2026-11-29", requests: 4 })], 3, now);
    expect(days.map((d) => d.day)).toEqual(["2026-11-28", "2026-11-29", "2026-11-30"]);
    expect(days.map((d) => d.requests)).toEqual([0, 4, 0]);
  });

  it("crosses a month end", () => {
    const days = fillDays([], 2, new Date("2026-12-01T01:00:00Z"));
    expect(days.map((d) => d.day)).toEqual(["2026-11-30", "2026-12-01"]);
  });
});

describe("totals and shares", () => {
  it("adds up the days", () => {
    const sum = totals([
      day({ requests: 10, errors: 1, cached: 2, input_tokens: 100, output_tokens: 20 }),
      day({ requests: 5, input_tokens: 50, output_tokens: 5 }),
    ]);
    expect(sum).toEqual({ requests: 15, errors: 1, cached: 2, tokens: 175 });
  });

  it("does not divide by zero", () => {
    expect(share(1, 0)).toBe(0);
    expect(share(1, 4)).toBe(0.25);
  });

  it("measures the budget only when there is one", () => {
    expect(budgetUse(500, 0)).toBeNull();
    expect(budgetUse(1500, 1000)).toBe(1.5);
  });
});

describe("labels", () => {
  it("names purposes", () => {
    expect(purposeLabel("rewrite")).toBe("Follow-up rewrites");
    expect(purposeLabel("other")).toBe("other");
  });

  it("lists the routes in a fixed order and skips empty ones", () => {
    expect(
      routes({ fast: ["groq:small"], answer: ["groq:big", "groq:small"], default: [], extra: ["x"] }),
    ).toEqual([
      { label: "Answers", chain: ["groq:big", "groq:small"] },
      { label: "Follow-up rewrites", chain: ["groq:small"] },
      { label: "extra", chain: ["x"] },
    ]);
  });

  it("labels each day of the chart", () => {
    expect(tokenSeries([day({ day: "2026-11-05", input_tokens: 3, output_tokens: 1 })])).toEqual([
      { label: "Nov 5", values: [3, 1] },
    ]);
  });
});
