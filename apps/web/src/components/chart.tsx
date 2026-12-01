"use client";

import { useLayoutEffect, useRef, useState } from "react";

import { type ChartDatum, type ChartSeries, labelStep, niceScale, project } from "@/lib/chart";
import { cn } from "@/lib/cn";

/**
 * A bar or line chart drawn with plain SVG. It is a picture of a table that is also on the
 * page: the table stays the source of truth, so the chart is one image for screen readers.
 *
 * The palette is neutral on purpose (the accent color is kept for citations). With two
 * series the bars are stacked, the darker one at the bottom, and a legend names them.
 */

const FILL = { strong: "fill-ink/75", soft: "fill-faint/70" } as const;
const SWATCH = { strong: "bg-ink/75", soft: "bg-faint/70" } as const;

const MARGIN = { top: 10, right: 8, bottom: 26 };
const RADIUS = 4;
/** The gap between stacked segments, in the surface color. */
const GAP = 2;
const CHAR_WIDTH = 6.4; // about one character of 11px text
const MAX_LABEL_CHARS = 14;

function useElementWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) setWidth(Math.floor(entry.contentRect.width));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** A bar from `base` to `end` (pixel y values) with the far end rounded. */
function barPath(x: number, width: number, base: number, end: number, round: boolean): string {
  const height = Math.abs(base - end);
  const r = round ? Math.min(RADIUS, width / 2, height) : 0;
  if (end <= base) {
    // Grows up from the baseline.
    return `M${x},${base}V${end + r}Q${x},${end} ${x + r},${end}H${x + width - r}Q${x + width},${end} ${x + width},${end + r}V${base}Z`;
  }
  // A negative value grows down.
  return `M${x},${base}V${end - r}Q${x},${end} ${x + r},${end}H${x + width - r}Q${x + width},${end} ${x + width},${end - r}V${base}Z`;
}

function shorten(label: string): string {
  return label.length > MAX_LABEL_CHARS ? `${label.slice(0, MAX_LABEL_CHARS - 1)}…` : label;
}

export function Chart({
  type,
  data,
  series,
  label,
  formatValue,
  formatTick,
  height = 240,
}: {
  type: "bar" | "line";
  data: readonly ChartDatum[];
  series: readonly ChartSeries[];
  /** What the chart shows, for screen readers. */
  label: string;
  /** A value in the tooltip. */
  formatValue: (value: number) => string;
  /** A value on the axis (short). */
  formatTick: (value: number) => string;
  height?: number;
}) {
  const [ref, width] = useElementWidth();
  const [active, setActive] = useState<number | null>(null);
  const stacked = type === "bar" && series.length > 1;

  // Stacked bars are measured by their totals; anything else by each value.
  const extents = data.flatMap((d) =>
    stacked ? [d.values.reduce((sum, v) => sum + Math.max(0, v), 0)] : d.values,
  );
  const scale = niceScale(extents);
  const tickWidth = Math.max(...scale.ticks.map((t) => formatTick(t).length)) * CHAR_WIDTH;
  const left = Math.ceil(tickWidth) + 10;
  const plotWidth = Math.max(0, width - left - MARGIN.right);
  const plotBottom = height - MARGIN.bottom;
  const y = (value: number) => project(value, scale, plotBottom, MARGIN.top);
  const band = data.length > 0 ? plotWidth / data.length : 0;
  const barWidth = Math.max(2, Math.min(36, band * 0.62));
  const center = (index: number) => left + band * (index + 0.5);
  const longest = Math.max(0, ...data.map((d) => shorten(d.label).length));
  const every = labelStep(data.length, band, longest * CHAR_WIDTH + 12);
  const showMarkers = type === "line" && data.length <= 16;
  const hovered = active === null ? undefined : data[active];

  return (
    <div>
      {series.length > 1 && (
        <ul className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
          {series.map((s) => (
            <li key={s.name} className="flex items-center gap-1.5">
              <span aria-hidden className={cn("size-2.5 rounded-[3px]", SWATCH[s.tone])} />
              {s.name}
            </li>
          ))}
        </ul>
      )}
      <div ref={ref} className="relative w-full" style={{ height }} onPointerLeave={() => setActive(null)}>
        {width > 0 && (
          <svg role="img" aria-label={label} width={width} height={height} className="block overflow-visible">
            {/* Grid and value axis */}
            {scale.ticks.map((tick) => (
              <g key={tick}>
                <line
                  x1={left}
                  x2={width - MARGIN.right}
                  y1={y(tick)}
                  y2={y(tick)}
                  className={tick === 0 ? "stroke-line-strong" : "stroke-line"}
                  strokeDasharray={tick === 0 ? undefined : "2 3"}
                />
                <text
                  x={left - 8}
                  y={y(tick)}
                  textAnchor="end"
                  dominantBaseline="middle"
                  className="fill-muted text-[11px] tabular-nums"
                >
                  {formatTick(tick)}
                </text>
              </g>
            ))}

            {/* Category axis */}
            {data.map((d, index) =>
              index % every === 0 ? (
                <text
                  key={index}
                  x={center(index)}
                  y={height - 8}
                  textAnchor="middle"
                  className="fill-muted text-[11px]"
                >
                  {shorten(d.label)}
                </text>
              ) : null,
            )}

            {type === "bar" &&
              data.map((d, index) => {
                const x = center(index) - barWidth / 2;
                const dim = active !== null && active !== index;
                if (!stacked) {
                  const value = d.values[0] ?? 0;
                  if (value === 0) return null;
                  return (
                    <path
                      key={index}
                      d={barPath(x, barWidth, y(0), y(value), true)}
                      className={cn(FILL[series[0]?.tone ?? "strong"], "transition-opacity", dim && "opacity-40")}
                    />
                  );
                }
                // Stacked: each segment sits on the one below, with a small gap between them.
                const positive = d.values.map((v) => Math.max(0, v));
                const top = positive.findLastIndex((v) => v > 0);
                let base = 0;
                return (
                  <g key={index} className={cn("transition-opacity", dim && "opacity-40")}>
                    {positive.map((value, s) => {
                      if (value === 0) return null;
                      const from = y(base) - (base > 0 ? GAP : 0);
                      base += value;
                      const to = Math.min(y(base), from - 1);
                      return (
                        <path
                          key={s}
                          d={barPath(x, barWidth, from, to, s === top)}
                          className={FILL[series[s]?.tone ?? "strong"]}
                        />
                      );
                    })}
                  </g>
                );
              })}

            {type === "line" && data.length > 0 && (
              <>
                {active !== null && (
                  <line
                    x1={center(active)}
                    x2={center(active)}
                    y1={MARGIN.top}
                    y2={plotBottom}
                    className="stroke-line-strong"
                  />
                )}
                <path
                  d={data.map((d, i) => `${i === 0 ? "M" : "L"}${center(i)},${y(d.values[0] ?? 0)}`).join("")}
                  fill="none"
                  strokeWidth={2}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  className="stroke-ink/75"
                />
                {data.map((d, i) =>
                  showMarkers || active === i ? (
                    <circle
                      key={i}
                      cx={center(i)}
                      cy={y(d.values[0] ?? 0)}
                      r={active === i ? 5 : 4}
                      strokeWidth={2}
                      className="fill-surface stroke-ink/75"
                    />
                  ) : null,
                )}
              </>
            )}

            {/* Hover targets: the whole column, bigger than the mark. */}
            {data.map((_, index) => (
              <rect
                key={index}
                x={left + band * index}
                y={MARGIN.top}
                width={band}
                height={plotBottom - MARGIN.top}
                fill="transparent"
                onPointerEnter={() => setActive(index)}
                onPointerDown={() => setActive(index)}
              />
            ))}
          </svg>
        )}

        {hovered && active !== null && (
          <div
            aria-hidden
            className="pointer-events-none absolute top-0 z-10 min-w-28 -translate-x-1/2 rounded-lg border border-line bg-surface px-2.5 py-1.5 text-xs shadow-pop"
            style={{ left: Math.min(Math.max(center(active), 70), Math.max(70, width - 70)) }}
          >
            <p className="font-medium">{hovered.label}</p>
            {series.map((s, i) => (
              <p key={s.name} className="mt-0.5 flex items-center gap-1.5 text-muted">
                {series.length > 1 && <span className={cn("size-2 rounded-[2px]", SWATCH[s.tone])} />}
                <span className="flex-1">{s.name}</span>
                <span className="font-mono text-ink tabular-nums">{formatValue(hovered.values[i] ?? 0)}</span>
              </p>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
