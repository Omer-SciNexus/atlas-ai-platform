"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { type ReactNode, useState } from "react";

import { Chart } from "@/components/chart";
import { Page } from "@/components/shell";
import { Disclosure } from "@/components/ui/disclosure";
import { Locked } from "@/components/ui/locked";
import { ErrorNotice } from "@/components/ui/notice";
import { Segmented } from "@/components/ui/segmented";
import { Spinner } from "@/components/ui/spinner";
import { getUsage } from "@/lib/api/endpoints";
import { queryKeys, useCan } from "@/lib/api/hooks";
import type { DayUsage, GroupUsage, UsageReport } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { formatCompact, formatMs, formatNumber, formatPercent } from "@/lib/format";

import { budgetUse, fillDays, purposeLabel, routes, share, tokenSeries, totals } from "./usage";

const PERIODS = [
  { value: "7", label: "7 days" },
  { value: "14", label: "14 days" },
  { value: "30", label: "30 days" },
] as const;

type Period = (typeof PERIODS)[number]["value"];

const CARD = "rounded-xl border border-line bg-surface";
const HEAD = "h-9 px-3 text-xs font-medium whitespace-nowrap text-muted";
const CELL = "px-3 py-2.5 whitespace-nowrap tabular-nums";

function Tile({ label, value, children }: { label: string; value: string; children?: ReactNode }) {
  return (
    <div className={cn(CARD, "p-4")}>
      <p className="text-xs font-medium text-muted">{label}</p>
      <p className="mt-1.5 text-2xl leading-8 font-semibold tracking-tight tabular-nums">{value}</p>
      <div className="mt-1 text-xs leading-5 text-muted">{children}</div>
    </div>
  );
}

/** Tokens used today against the daily budget. The bar turns amber near the limit and red at it. */
function BudgetTile({ report }: { report: UsageReport }) {
  const used = budgetUse(report.tokens_today, report.daily_token_budget);
  return (
    <Tile label="Tokens today" value={formatCompact(report.tokens_today)}>
      {used === null ? (
        <p>No daily limit</p>
      ) : (
        <>
          <p>
            {formatPercent(Math.min(used, 9.99))} of {formatCompact(report.daily_token_budget)} daily budget
          </p>
          <div
            role="meter"
            aria-label="Share of today's token budget used"
            aria-valuemin={0}
            aria-valuemax={report.daily_token_budget}
            aria-valuenow={Math.min(report.tokens_today, report.daily_token_budget)}
            className="mt-2 h-1.5 overflow-hidden rounded-full bg-raised"
          >
            <div
              className={cn(
                "h-full rounded-full transition-[width]",
                used >= 1 ? "bg-danger" : used >= 0.8 ? "bg-warn" : "bg-ink/70",
              )}
              style={{ width: `${Math.min(100, used * 100)}%` }}
            />
          </div>
        </>
      )}
    </Tile>
  );
}

function GroupTable({
  title,
  groups,
  label,
}: {
  title: string;
  groups: GroupUsage[];
  label: (name: string) => string;
}) {
  return (
    <section aria-label={title} className={cn(CARD, "overflow-hidden")}>
      <h2 className="border-b border-line px-3 py-2.5 text-[13px] font-semibold">{title}</h2>
      {groups.length === 0 ? (
        <p className="px-3 py-4 text-[13px] text-muted">No calls in this period.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="border-b border-line bg-subtle/60">
                <th scope="col" className={HEAD}>
                  Name
                </th>
                <th scope="col" className={cn(HEAD, "text-right")}>
                  Calls
                </th>
                <th scope="col" className={cn(HEAD, "text-right")}>
                  Tokens
                </th>
                <th scope="col" className={cn(HEAD, "text-right")}>
                  Avg. time
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {groups.map((group) => (
                <tr key={group.name}>
                  <td className="max-w-56 truncate px-3 py-2.5 font-medium" title={group.name}>
                    {label(group.name)}
                  </td>
                  <td className={cn(CELL, "text-right text-muted")}>{formatNumber(group.requests)}</td>
                  <td className={cn(CELL, "text-right text-muted")}>{formatNumber(group.tokens)}</td>
                  <td className={cn(CELL, "text-right text-muted")}>{formatMs(group.avg_latency_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function DayTable({ days }: { days: DayUsage[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead>
          <tr className="text-muted">
            <th scope="col" className="py-1.5 pr-3 font-medium">
              Day (UTC)
            </th>
            {["Calls", "Errors", "From cache", "Input tokens", "Output tokens"].map((name) => (
              <th key={name} scope="col" className="py-1.5 pl-3 text-right font-medium whitespace-nowrap">
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line tabular-nums">
          {[...days].reverse().map((day) => (
            <tr key={day.day}>
              <td className="py-1.5 pr-3 font-mono">{day.day}</td>
              {[day.requests, day.errors, day.cached, day.input_tokens, day.output_tokens].map((value, index) => (
                <td key={index} className="py-1.5 pl-3 text-right">
                  {formatNumber(value)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Report({ report, period }: { report: UsageReport; period: number }) {
  const days = fillDays(report.days, period);
  const sum = totals(days);
  const chain = routes(report.models);

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <BudgetTile report={report} />
        <Tile label="Model calls" value={formatNumber(sum.requests)}>
          {formatCompact(sum.tokens)} tokens in {period} days
        </Tile>
        <Tile label="Error rate" value={formatPercent(share(sum.errors, sum.requests))}>
          {formatNumber(sum.errors)} failed {sum.errors === 1 ? "call" : "calls"}
        </Tile>
        <Tile label="Cache hits" value={formatPercent(share(sum.cached, sum.requests))}>
          {formatNumber(sum.cached)} answered without a model call
        </Tile>
      </div>

      <figure className={cn(CARD, "p-4")}>
        <figcaption className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <span className="text-[13px] font-semibold">Tokens per day</span>
          <span className="text-xs text-muted">UTC days</span>
        </figcaption>
        <Chart
          type="bar"
          data={tokenSeries(days)}
          series={[
            { name: "Input", tone: "strong" },
            { name: "Output", tone: "soft" },
          ]}
          label={`Stacked bar chart of input and output tokens per day for the last ${period} days. The table below has the values.`}
          formatValue={formatNumber}
          formatTick={formatCompact}
        />
        <Disclosure summary="Show as a table" className="mt-4">
          <DayTable days={days} />
        </Disclosure>
      </figure>

      <div className="grid gap-4 lg:grid-cols-2">
        <GroupTable title="By model" groups={report.by_model} label={(name) => name} />
        <GroupTable title="By purpose" groups={report.by_purpose} label={purposeLabel} />
      </div>

      <section aria-labelledby="routing-title" className={cn(CARD, "p-4")}>
        <h2 id="routing-title" className="text-[13px] font-semibold">
          Model routing
        </h2>
        <p className="mt-0.5 text-xs leading-5 text-muted">
          Models are tried in this order. When one is busy or down, the next one answers.
        </p>
        {chain.length === 0 ? (
          <p className="mt-3 text-[13px] text-muted">No models are configured.</p>
        ) : (
          <dl className="mt-3 space-y-2.5">
            {chain.map((route) => (
              <div key={route.label} className="sm:flex sm:items-baseline sm:gap-3">
                <dt className="w-44 shrink-0 text-[13px] font-medium">{route.label}</dt>
                <dd className="mt-1 flex flex-wrap items-center gap-1.5 sm:mt-0">
                  {route.chain.map((model, index) => (
                    <span key={`${model}-${index}`} className="flex items-center gap-1.5">
                      {index > 0 && <ArrowRight aria-label="then" className="size-3 text-faint" />}
                      <code className="rounded-md border border-line bg-subtle px-1.5 py-0.5 font-mono text-[11px]">
                        {model}
                      </code>
                    </span>
                  ))}
                </dd>
              </div>
            ))}
          </dl>
        )}
      </section>
    </div>
  );
}

function Usage() {
  const [period, setPeriod] = useState<Period>("14");
  const days = Number(period);
  const usage = useQuery({ queryKey: queryKeys.usage(days), queryFn: () => getUsage(days) });

  return (
    <div className="space-y-5">
      <Segmented label="Period" options={PERIODS} value={period} onChange={setPeriod} />
      {usage.isPending && (
        <p className="flex items-center gap-2 py-6 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Loading usage…
        </p>
      )}
      {usage.isError && <ErrorNotice error={usage.error} />}
      {usage.isSuccess && <Report report={usage.data} period={days} />}
    </div>
  );
}

export function UsageView() {
  const canRead = useCan("audit:read");
  return (
    <Page
      title="Usage"
      description="AI model calls in your organization: tokens, errors, cache hits and which model answered."
    >
      {canRead ? (
        <Usage />
      ) : (
        <Locked title="Admins only">
          Your role cannot see model usage. Ask an admin or the owner of your organization.
        </Locked>
      )}
    </Page>
  );
}
