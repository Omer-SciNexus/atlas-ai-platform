import { describe, expect, it } from "vitest";

import type { AnalyticsResult } from "@/lib/api/types";

import { chartData, chartLabel, columnTitle, MAX_CHART_POINTS } from "./result";

function result(change: Partial<AnalyticsResult>): AnalyticsResult {
  return {
    question: "q",
    sql: "SELECT 1",
    explanation: "",
    columns: ["category", "total_spending"],
    rows: [
      ["dining", -1200.5],
      ["travel", -800],
    ],
    row_count: 2,
    truncated: false,
    chart: { type: "bar", x: "category", y: "total_spending" },
    attempts: 1,
    model: null,
    ...change,
  };
}

describe("chartData", () => {
  it("reads the chart's columns from the rows", () => {
    const chart = chartData(result({}))!;
    expect(chart.type).toBe("bar");
    expect(chart.data).toEqual([
      { label: "dining", values: [-1200.5] },
      { label: "travel", values: [-800] },
    ]);
    expect(chart.money).toBe(true);
    expect(chart.valueName).toBe("Total spending");
  });

  it("has nothing to draw without a chart or with unknown columns", () => {
    expect(chartData(result({ chart: null }))).toBeNull();
    expect(chartData(result({ chart: { type: "bar", x: "nope", y: "total_spending" } }))).toBeNull();
  });

  it("skips rows without a number and draws none when no row has one", () => {
    const chart = chartData(
      result({
        rows: [
          ["a", 1],
          ["b", null],
          ["c", "3.5"],
        ],
      }),
    )!;
    expect(chart.data.map((d) => d.values[0])).toEqual([1, 3.5]);
    expect(chartData(result({ rows: [["a", "n/a"]] }))).toBeNull();
  });

  it("labels monthly dates by month", () => {
    const chart = chartData(
      result({
        columns: ["month", "flagged"],
        rows: [
          ["2026-01-01T00:00:00+00:00", 4],
          ["2026-02-01T00:00:00+00:00", 7],
        ],
        chart: { type: "line", x: "month", y: "flagged" },
      }),
    )!;
    expect(chart.data.map((d) => d.label)).toEqual(["Jan", "Feb"]);
    expect(chart.money).toBe(false);
  });

  it("draws at most the first points and counts the rest", () => {
    const rows = Array.from({ length: MAX_CHART_POINTS + 5 }, (_, i) => [`c${i}`, i]);
    const chart = chartData(result({ rows }))!;
    expect(chart.data).toHaveLength(MAX_CHART_POINTS);
    expect(chart.hidden).toBe(5);
  });
});

describe("labels", () => {
  it("turns column names into words", () => {
    expect(columnTitle("total_spending")).toBe("Total spending");
  });

  it("describes the chart for screen readers", () => {
    expect(chartLabel(chartData(result({}))!, "category")).toBe(
      "Bar chart of total spending by category, 2 points. The table below has the values.",
    );
  });
});
