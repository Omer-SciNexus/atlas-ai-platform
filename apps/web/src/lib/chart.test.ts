import { describe, expect, it } from "vitest";

import {
  categoryLabels,
  columnKind,
  formatCell,
  labelStep,
  niceScale,
  niceStep,
  project,
  toNumber,
} from "./chart";

describe("niceScale", () => {
  it("starts at zero and ends on a round number", () => {
    expect(niceScale([12, 87, 45])).toEqual({ min: 0, max: 100, ticks: [0, 25, 50, 75, 100] });
  });

  it("goes below zero for negative values", () => {
    const scale = niceScale([-1200, 3400]);
    expect(scale.min).toBeLessThanOrEqual(-1200);
    expect(scale.max).toBeGreaterThanOrEqual(3400);
    expect(scale.ticks).toContain(0);
  });

  it("handles only negative values", () => {
    const scale = niceScale([-5, -40]);
    expect(scale.max).toBe(0);
    expect(scale.min).toBeLessThanOrEqual(-40);
  });

  it("gives a usable scale when every value is zero or there are none", () => {
    expect(niceScale([0, 0]).max).toBeGreaterThan(0);
    expect(niceScale([]).ticks.length).toBeGreaterThan(1);
  });

  it("keeps small steps free of floating-point noise", () => {
    expect(niceScale([0.3]).ticks).toEqual([0, 0.1, 0.2, 0.3]);
  });

  it("picks round steps", () => {
    expect(niceStep(100, 4)).toBe(25);
    expect(niceStep(7, 4)).toBe(2);
    expect(niceStep(1_000_000, 5)).toBe(200_000);
  });
});

describe("project", () => {
  it("maps the scale onto pixels, flipped for a y axis", () => {
    const scale = { min: 0, max: 100, ticks: [] };
    expect(project(0, scale, 200, 0)).toBe(200);
    expect(project(50, scale, 200, 0)).toBe(100);
  });
});

describe("labelStep", () => {
  it("skips labels that would overlap", () => {
    expect(labelStep(30, 10, 36)).toBe(4);
    expect(labelStep(5, 80, 36)).toBe(1);
  });
});

describe("toNumber", () => {
  it("reads numbers and numeric strings only", () => {
    expect(toNumber(12.5)).toBe(12.5);
    expect(toNumber("-1234.50")).toBe(-1234.5);
    expect(toNumber("12 apples")).toBeNull();
    expect(toNumber(null)).toBeNull();
    expect(toNumber(Number.NaN)).toBeNull();
  });
});

describe("categoryLabels", () => {
  it("shows the first of each month as the month", () => {
    expect(categoryLabels(["2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"])).toEqual([
      "Jan",
      "Feb",
    ]);
  });

  it("adds the year when the months span years", () => {
    expect(categoryLabels(["2025-12-01", "2026-01-01"])).toEqual(["Dec 2025", "Jan 2026"]);
  });

  it("shows days when the dates are not month starts", () => {
    expect(categoryLabels(["2026-11-05", "2026-11-06"])).toEqual(["Nov 5", "Nov 6"]);
  });

  it("does not move a UTC midnight to the day before", () => {
    expect(categoryLabels(["2026-03-01T00:00:00Z"])).toEqual(["Mar"]);
  });

  it("leaves other values as text", () => {
    expect(categoryLabels(["retail", null, 3])).toEqual(["retail", "(none)", "3"]);
  });
});

describe("columnKind and formatCell", () => {
  it("formats money, counts and ids", () => {
    expect(columnKind("total_spending", [-1200.5, 30])).toBe("money");
    expect(formatCell(-1200.5, "money")).toBe("-$1,200.50");
    expect(columnKind("customers", [1200, null])).toBe("number");
    expect(formatCell(1200, "number")).toBe("1,200");
    expect(columnKind("customer_id", [1042])).toBe("id");
    expect(formatCell(1042, "id")).toBe("1042");
  });

  it("shortens dates at midnight and keeps times", () => {
    expect(columnKind("month", ["2026-01-01T00:00:00+00:00"])).toBe("date");
    expect(formatCell("2026-01-01T00:00:00+00:00", "date")).toBe("2026-01-01");
    expect(formatCell("2026-01-01T09:30:00+00:00", "date")).toBe("2026-01-01 09:30:00+00:00");
  });

  it("shows empty and yes/no values", () => {
    expect(columnKind("segment", ["retail", "corporate"])).toBe("text");
    expect(formatCell(null, "text")).toBe("–");
    expect(formatCell(true, "text")).toBe("Yes");
  });
});
