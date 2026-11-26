import type { AnalyticsResult } from "@/lib/api/types";
import { categoryLabels, type ChartDatum, columnKind, toNumber } from "@/lib/chart";

/** More points than this make bars too thin to read; the table has the rest. */
export const MAX_CHART_POINTS = 60;

export interface ChartData {
  type: "bar" | "line";
  data: ChartDatum[];
  /** The name of the value column, for the legend and tooltip. */
  valueName: string;
  money: boolean;
  /** Rows that were left out because there were too many. */
  hidden: number;
}

/** "total_spending" -> "Total spending". */
export function columnTitle(name: string): string {
  const words = name.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * The points to draw for a result, or null when there is nothing to chart: the model did
 * not suggest a chart, a column is missing, or the values are not numbers.
 */
export function chartData(result: AnalyticsResult): ChartData | null {
  const { chart, columns, rows } = result;
  if (!chart) return null;
  const xIndex = columns.indexOf(chart.x);
  const yIndex = columns.indexOf(chart.y);
  if (xIndex === -1 || yIndex === -1) return null;

  const points = rows
    .map((row) => ({ x: row[xIndex], y: toNumber(row[yIndex]) }))
    .filter((point): point is { x: (typeof point)["x"]; y: number } => point.y !== null);
  if (points.length === 0) return null;

  const shown = points.slice(0, MAX_CHART_POINTS);
  const labels = categoryLabels(shown.map((p) => p.x));
  return {
    type: chart.type,
    data: shown.map((point, index) => ({ label: labels[index]!, values: [point.y] })),
    valueName: columnTitle(chart.y),
    money: columnKind(chart.y, shown.map((p) => p.y)) === "money",
    hidden: points.length - shown.length,
  };
}

/** A sentence for screen readers that says what the chart shows. */
export function chartLabel(chart: ChartData, xName: string): string {
  const kind = chart.type === "bar" ? "Bar chart" : "Line chart";
  return `${kind} of ${chart.valueName.toLowerCase()} by ${columnTitle(xName).toLowerCase()}, ${chart.data.length} ${chart.data.length === 1 ? "point" : "points"}. The table below has the values.`;
}
