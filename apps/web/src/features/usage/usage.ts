import type { ChartDatum } from "@/lib/chart";
import type { DayUsage, UsageReport } from "@/lib/api/types";

const PURPOSE_LABELS: Record<string, string> = {
  answer: "Answers",
  rewrite: "Follow-up rewrites",
  sql: "Analytics queries",
  agent: "Agent steps",
  judge: "Answer checks (judge)",
};

/** What a model call was for, in words. An unknown purpose is shown as it is. */
export function purposeLabel(purpose: string): string {
  return PURPOSE_LABELS[purpose] ?? purpose;
}

const ROUTE_LABELS: Array<[key: string, label: string]> = [
  ["answer", "Answers"],
  ["default", "Analytics and agents"],
  ["fast", "Follow-up rewrites"],
];

/** "Answers: a → b". Each route lists its models in the order they are tried. */
export function routes(models: UsageReport["models"]): Array<{ label: string; chain: string[] }> {
  const known = ROUTE_LABELS.filter(([key]) => (models[key]?.length ?? 0) > 0).map(([key, label]) => ({
    label,
    chain: models[key]!,
  }));
  const others = Object.entries(models)
    .filter(([key, chain]) => !ROUTE_LABELS.some(([k]) => k === key) && chain.length > 0)
    .map(([key, chain]) => ({ label: key, chain }));
  return [...known, ...others];
}

function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/**
 * One entry per day for the last `count` days up to `today` (UTC), oldest first. The API
 * leaves out days without calls; they are filled with zeros so the chart has no gaps.
 */
export function fillDays(days: readonly DayUsage[], count: number, now: Date = new Date()): DayUsage[] {
  const byDay = new Map(days.map((day) => [day.day, day]));
  const result: DayUsage[] = [];
  for (let back = count - 1; back >= 0; back -= 1) {
    const date = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - back));
    const day = isoDay(date);
    result.push(
      byDay.get(day) ?? { day, requests: 0, errors: 0, cached: 0, input_tokens: 0, output_tokens: 0 },
    );
  }
  return result;
}

export interface Totals {
  requests: number;
  errors: number;
  cached: number;
  tokens: number;
}

export function totals(days: readonly DayUsage[]): Totals {
  return days.reduce(
    (sum, day) => ({
      requests: sum.requests + day.requests,
      errors: sum.errors + day.errors,
      cached: sum.cached + day.cached,
      tokens: sum.tokens + day.input_tokens + day.output_tokens,
    }),
    { requests: 0, errors: 0, cached: 0, tokens: 0 },
  );
}

/** part / whole, or 0 when there is no whole. */
export function share(part: number, whole: number): number {
  return whole > 0 ? part / whole : 0;
}

/** How much of the daily budget is used (0 to 1, can pass 1), or null when there is no budget. */
export function budgetUse(tokensToday: number, budget: number): number | null {
  return budget > 0 ? tokensToday / budget : null;
}

/** The input and output tokens of each day, for a stacked bar chart. */
export function tokenSeries(days: readonly DayUsage[]): ChartDatum[] {
  return days.map((day) => ({
    label: new Intl.DateTimeFormat("en", { month: "short", day: "numeric", timeZone: "UTC" }).format(
      new Date(`${day.day}T00:00:00Z`),
    ),
    values: [day.input_tokens, day.output_tokens],
  }));
}
