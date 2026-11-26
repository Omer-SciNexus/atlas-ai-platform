/**
 * Small helpers for the SVG charts and data tables: scales with round tick values, and
 * labels for values that come back from a database query.
 */
import { formatMoney, formatNumber } from "./format";

export interface ChartSeries {
  name: string;
  tone: "strong" | "soft";
}

export interface ChartDatum {
  label: string;
  /** One value per series. */
  values: number[];
}

export interface Scale {
  min: number;
  max: number;
  ticks: number[];
}

/** A round step (1, 2, 2.5 or 5 times a power of ten) that splits `range` into about `count`. */
export function niceStep(range: number, count: number): number {
  const rough = range / Math.max(1, count);
  const power = 10 ** Math.floor(Math.log10(rough));
  const fraction = rough / power;
  const nice = fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 2.5 ? 2.5 : fraction <= 5 ? 5 : 10;
  return nice * power;
}

/**
 * The value axis for some numbers. It always includes zero, so a bar's length is its value,
 * and it extends below zero when a value is negative.
 */
export function niceScale(values: readonly number[], count = 4): Scale {
  const finite = values.filter(Number.isFinite);
  const low = Math.min(0, ...finite);
  let high = Math.max(0, ...finite);
  if (low === high) high = low + 1; // nothing but zeros
  const step = niceStep(high - low, count);
  const min = Math.floor(low / step) * step;
  const max = Math.ceil(high / step) * step;
  // Adding steps in floating point drifts (0.1 + 0.2); round each tick to the step's precision.
  const decimals = Math.max(0, -Math.floor(Math.log10(step)) + 1);
  const ticks: number[] = [];
  for (let i = 0; min + i * step <= max + step / 2; i += 1) {
    ticks.push(Number((min + i * step).toFixed(decimals)) + 0); // + 0 turns -0 into 0
  }
  return { min: ticks[0]!, max: ticks.at(-1)!, ticks };
}

/** Where `value` falls on a pixel range: `from` at the scale's min, `to` at its max. */
export function project(value: number, scale: Scale, from: number, to: number): number {
  return from + ((value - scale.min) / (scale.max - scale.min)) * (to - from);
}

/** Show every n-th label along an axis so they do not overlap. */
export function labelStep(count: number, band: number, labelWidth: number): number {
  if (count === 0 || band <= 0) return 1;
  return Math.max(1, Math.ceil(labelWidth / band));
}

/** A number, or a number in a string (some drivers send decimals as text); otherwise null. */
export function toNumber(value: unknown): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "" && /^-?\d+(\.\d+)?$/.test(value.trim())) {
    return Number(value);
  }
  return null;
}

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$/;

interface DateParts {
  year: number;
  month: number;
  day: number;
  /** True when there is no time, or it is midnight. */
  midnight: boolean;
}

function dateParts(value: unknown): DateParts | null {
  if (typeof value !== "string") return null;
  const match = ISO_DATE.exec(value);
  if (!match) return null;
  const [, year, month, day, hour = "00", minute = "00", second = "00"] = match;
  return {
    year: Number(year),
    month: Number(month),
    day: Number(day),
    midnight: hour === "00" && minute === "00" && second === "00",
  };
}

function dateLabel(parts: DateParts, options: Intl.DateTimeFormatOptions): string {
  // Read as a calendar date, so no time zone can move it to the day before.
  const date = new Date(Date.UTC(parts.year, parts.month - 1, parts.day));
  return new Intl.DateTimeFormat("en", { ...options, timeZone: "UTC" }).format(date);
}

/**
 * Labels for the categories of a chart. Dates are shortened: a month ("Mar 2026", or "Mar"
 * when all are in one year) when every date is the first of its month, otherwise a day.
 */
export function categoryLabels(values: readonly unknown[]): string[] {
  const dates = values.map(dateParts);
  if (values.length > 0 && dates.every((d) => d?.midnight)) {
    const parts = dates as DateParts[];
    const oneYear = parts.every((d) => d.year === parts[0]!.year);
    const months = parts.every((d) => d.day === 1);
    return parts.map((d) =>
      dateLabel(
        d,
        months
          ? oneYear
            ? { month: "short" }
            : { month: "short", year: "numeric" }
          : oneYear
            ? { month: "short", day: "numeric" }
            : { month: "short", day: "numeric", year: "numeric" },
      ),
    );
  }
  return values.map((value) => (value === null || value === undefined ? "(none)" : String(value)));
}

export type ColumnKind = "money" | "number" | "id" | "date" | "text";

const MONEY = /(amount|balance|spend|spent|spending|revenue|usd|dollar|limit|cost|price|paid|income|outflow|inflow|deposit)/i;
const ID = /(^id$|_id$|^year$|_year$|^month_number$)/i;

/** How to show a column: from its name and the values in it. */
export function columnKind(name: string, values: readonly unknown[]): ColumnKind {
  const present = values.filter((value) => value !== null && value !== undefined);
  if (present.length > 0 && present.every((value) => typeof value === "number")) {
    if (ID.test(name)) return "id";
    return MONEY.test(name) ? "money" : "number";
  }
  if (present.length > 0 && present.every((value) => dateParts(value) !== null)) return "date";
  return "text";
}

/** One table cell as text. */
export function formatCell(value: unknown, kind: ColumnKind): string {
  if (value === null || value === undefined) return "–";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  switch (kind) {
    case "money":
      return typeof value === "number" ? formatMoney(value) : String(value);
    case "number":
      return typeof value === "number" ? formatNumber(value) : String(value);
    case "date": {
      const parts = dateParts(value);
      // A date at midnight is a day; keep the time when there is one.
      return parts?.midnight ? String(value).slice(0, 10) : String(value).replace("T", " ");
    }
    default:
      return typeof value === "object" ? JSON.stringify(value) : String(value);
  }
}

/** Whether a column should be right-aligned (numbers line up by their last digit). */
export function isNumeric(kind: ColumnKind): boolean {
  return kind === "money" || kind === "number" || kind === "id";
}
