const UNITS = ["B", "KB", "MB", "GB"] as const;

export function formatBytes(bytes: number): string {
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = unit === 0 || value >= 100 ? 0 : 1;
  return `${value.toFixed(digits)} ${UNITS[unit]}`;
}

const STEPS: Array<[limit: number, seconds: number, unit: Intl.RelativeTimeFormatUnit]> = [
  [60, 1, "second"],
  [3600, 60, "minute"],
  [86_400, 3600, "hour"],
  [2_592_000, 86_400, "day"],
  [31_536_000, 2_592_000, "month"],
  [Infinity, 31_536_000, "year"],
];

/** "3 minutes ago". `now` is a parameter so the function can be tested. */
export function formatRelativeTime(iso: string, now: Date = new Date()): string {
  const seconds = Math.round((new Date(iso).getTime() - now.getTime()) / 1000);
  const absolute = Math.abs(seconds);
  if (absolute < 10) return "just now";
  const formatter = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  for (const [limit, size, unit] of STEPS) {
    if (absolute < limit) return formatter.format(Math.round(seconds / size), unit);
  }
  return formatter.format(Math.round(seconds / 31_536_000), "year");
}

export function formatDateTime(iso: string): string {
  return new Intl.DateTimeFormat("en", { dateStyle: "medium", timeStyle: "medium" }).format(
    new Date(iso),
  );
}

/** Fused rank scores are small (about 0.03), so they need a third digit to be told apart. */
export function formatScore(score: number): string {
  return Math.abs(score) < 0.1 && score !== 0 ? score.toFixed(3) : score.toFixed(2);
}

/** 1,234 or 1,234.57: at most two decimals. */
export function formatNumber(value: number): string {
  return value.toLocaleString("en", { maximumFractionDigits: 2 });
}

/** 950, 12K, 1.2M: short enough for a chart axis or a tile. */
export function formatCompact(value: number): string {
  return new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

/** -$1,234.50 in full, or -$1.2K when `compact`. */
export function formatMoney(value: number, compact = false): string {
  return new Intl.NumberFormat("en", {
    style: "currency",
    currency: "USD",
    ...(compact
      ? { notation: "compact", maximumFractionDigits: 1 }
      : { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
  }).format(value);
}

/** 3.2% (one decimal under 10%, none above). */
export function formatPercent(fraction: number): string {
  const percent = fraction * 100;
  return `${percent < 10 && percent !== 0 ? percent.toFixed(1) : Math.round(percent)}%`;
}

/** 840 ms, or 2.4 s from a second up. */
export function formatMs(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}
