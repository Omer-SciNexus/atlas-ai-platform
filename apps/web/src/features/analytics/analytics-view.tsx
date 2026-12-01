"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { ArrowUp, Database, ShieldCheck } from "lucide-react";
import { useState } from "react";

import { Chart } from "@/components/chart";
import { Page } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Disclosure } from "@/components/ui/disclosure";
import { Locked } from "@/components/ui/locked";
import { ErrorNotice, Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { ApiError } from "@/lib/api/client";
import { getAnalyticsSchema, queryAnalytics } from "@/lib/api/endpoints";
import { queryKeys, useCan } from "@/lib/api/hooks";
import type { AnalyticsResult } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { formatCompact, formatMoney, formatNumber } from "@/lib/format";

import { chartData, chartLabel, columnTitle } from "./result";
import { ResultTable } from "./result-table";

/** The API accepts questions of 3 to 1,000 characters. */
const MIN_CHARS = 3;
const MAX_CHARS = 1000;
/** How many earlier results the page keeps. They are gone after a reload. */
const HISTORY_SIZE = 8;

const EXAMPLES = [
  "Total card spending by category last month",
  "How many customers are in each segment?",
  "Monthly count of flagged transactions in 2026",
  "Top 10 customers by total balance",
];

function SchemaPanel() {
  const schema = useQuery({
    queryKey: queryKeys.analyticsSchema,
    queryFn: getAnalyticsSchema,
    staleTime: Infinity,
  });
  return (
    <Disclosure
      summary="What you can ask about"
      aside={
        schema.isSuccess && (
          <span className="text-xs font-normal text-muted">{schema.data.length} tables</span>
        )
      }
    >
      {schema.isPending && (
        <p className="flex items-center gap-2 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Loading…
        </p>
      )}
      {schema.isError && <ErrorNotice error={schema.error} />}
      {schema.isSuccess && (
        <div className="grid gap-5 md:grid-cols-3">
          {schema.data.map((table) => (
            <div key={table.table} className="min-w-0">
              <h3 className="flex items-center gap-1.5 font-mono text-xs font-semibold">
                <Database aria-hidden className="size-3.5 text-faint" />
                {table.table}
              </h3>
              <dl className="mt-2 space-y-1.5">
                {table.columns.map((column) => (
                  <div key={column.name} className="text-xs leading-4">
                    <dt className="font-mono text-ink/90">{column.name}</dt>
                    <dd className="text-muted">{column.description}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </div>
      )}
    </Disclosure>
  );
}

function SqlBlock({ sql }: { sql: string }) {
  return (
    <Disclosure summary="SQL query" aside={<span className="font-mono text-[11px] text-faint">read-only</span>}>
      <div className="relative">
        <pre className="overflow-x-auto rounded-lg border border-line bg-subtle p-3 pr-20 font-mono text-xs leading-5 whitespace-pre-wrap">
          {sql}
        </pre>
        <div className="absolute top-1.5 right-1.5">
          <CopyButton text={sql} />
        </div>
      </div>
      <p className="mt-2.5 flex items-start gap-1.5 text-xs leading-5 text-muted">
        <ShieldCheck aria-hidden className="mt-0.5 size-3.5 shrink-0 text-ok" />
        Checked by Atlas: read-only, allowed tables only, runs with your organization&apos;s data only.
      </p>
    </Disclosure>
  );
}

function ResultView({ result }: { result: AnalyticsResult }) {
  const chart = chartData(result);
  const money = chart?.money ?? false;

  return (
    <section aria-label="Result" className="animate-rise space-y-4">
      <div>
        <h2 className="text-[17px] leading-6 font-semibold tracking-tight">{result.question}</h2>
        {result.sql !== null && result.explanation && (
          <p className="mt-1.5 text-sm leading-6 text-ink/80">{result.explanation}</p>
        )}
      </div>

      {result.sql === null ? (
        <Notice>
          <p className="font-medium">The data cannot answer this question.</p>
          {result.explanation && <p className="mt-1 text-muted">{result.explanation}</p>}
        </Notice>
      ) : (
        <>
          {chart && result.chart && (
            <figure className="rounded-xl border border-line bg-surface p-4">
              <figcaption className="mb-3 text-xs font-medium text-muted">
                {chart.valueName} by {columnTitle(result.chart.x).toLowerCase()}
                {chart.hidden > 0 && ` · first ${chart.data.length} rows`}
              </figcaption>
              <Chart
                type={chart.type}
                data={chart.data}
                series={[{ name: chart.valueName, tone: "strong" }]}
                label={chartLabel(chart, result.chart.x)}
                formatValue={(v) => (money ? formatMoney(v) : formatNumber(v))}
                formatTick={(v) => (money ? formatMoney(v, true) : formatCompact(v))}
              />
            </figure>
          )}

          {result.rows.length > 0 ? (
            <div>
              <ResultTable columns={result.columns} rows={result.rows} />
              <p className="mt-2 text-xs text-muted">
                {result.truncated
                  ? `Showing the first ${result.row_count.toLocaleString("en")} rows. More rows matched; ask a narrower question to see them.`
                  : `${result.row_count.toLocaleString("en")} ${result.row_count === 1 ? "row" : "rows"}`}
              </p>
            </div>
          ) : (
            <Notice>The query ran and found no rows.</Notice>
          )}

          {result.sql && <SqlBlock sql={result.sql} />}
        </>
      )}

      {result.model && (
        <p className="font-mono text-[11px] text-faint">
          {result.model}
          {result.attempts > 1 && ` · written in ${result.attempts} attempts`}
        </p>
      )}
    </section>
  );
}

function Analytics() {
  const [text, setText] = useState("");
  const [history, setHistory] = useState<AnalyticsResult[]>([]);
  const [shown, setShown] = useState<AnalyticsResult | null>(null);

  const run = useMutation({
    mutationFn: queryAnalytics,
    onSuccess: (result) => {
      setHistory((items) => [result, ...items].slice(0, HISTORY_SIZE));
      setShown(result);
    },
  });

  const question = text.trim();
  const valid = question.length >= MIN_CHARS && question.length <= MAX_CHARS;

  const ask = (value: string) => {
    if (run.isPending) return;
    setText(value);
    setShown(null);
    run.mutate(value);
  };

  return (
    <div className="space-y-6">
      <SchemaPanel />

      <div>
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (valid) ask(question);
          }}
        >
          <input
            type="text"
            aria-label="Question about your data"
            value={text}
            maxLength={MAX_CHARS}
            autoFocus
            onChange={(event) => setText(event.target.value)}
            placeholder="Ask about customers, accounts or transactions"
            className="h-10 min-w-0 flex-1 rounded-lg border border-line-strong bg-surface px-3 text-sm transition-colors outline-none placeholder:text-faint focus:border-ink/45"
          />
          <Button type="submit" size="lg" disabled={!valid || run.isPending}>
            {run.isPending ? <Spinner className="size-4" /> : <ArrowUp aria-hidden className="size-4" />}
            Ask
          </Button>
        </form>
        <ul aria-label="Example questions" className="mt-3 flex flex-wrap gap-1.5">
          {EXAMPLES.map((example) => (
            <li key={example}>
              <button
                type="button"
                disabled={run.isPending}
                onClick={() => ask(example)}
                className="h-7 rounded-full border border-line bg-surface px-3 text-xs text-muted transition-colors hover:border-line-strong hover:text-ink disabled:opacity-50"
              >
                {example}
              </button>
            </li>
          ))}
        </ul>
      </div>

      {run.isPending && (
        <div className="rounded-xl border border-line bg-subtle px-4 py-5" role="status">
          <p className="text-[15px] font-medium">{run.variables}</p>
          <p className="mt-2 flex items-center gap-2 text-[13px] text-muted">
            <Spinner className="size-3.5" /> Writing a query, checking it and running it. This takes a
            few seconds.
          </p>
        </div>
      )}

      {run.isError &&
        (run.error instanceof ApiError && run.error.status === 422 ? (
          <Notice tone="warn">
            <p className="font-medium">Atlas could not write a safe query for this question.</p>
            <p className="mt-1">{run.error.message}</p>
          </Notice>
        ) : (
          <ErrorNotice error={run.error} />
        ))}

      {shown && !run.isPending && <ResultView result={shown} />}

      {history.length > 1 && (
        <section aria-labelledby="history-title" className="border-t border-line pt-5">
          <h2 id="history-title" className="text-xs font-medium text-muted">
            Earlier on this page
          </h2>
          <ul className="mt-2 space-y-px">
            {history.map((item, index) => (
              <li key={index}>
                <button
                  type="button"
                  onClick={() => {
                    run.reset();
                    setShown(item);
                  }}
                  aria-current={item === shown ? "true" : undefined}
                  className={cn(
                    "flex w-full items-baseline gap-3 rounded-md px-2 py-1.5 text-left text-[13px] transition-colors",
                    item === shown ? "bg-raised" : "hover:bg-raised/60",
                  )}
                >
                  <span className="min-w-0 flex-1 truncate">{item.question}</span>
                  <span className="shrink-0 text-xs text-muted">
                    {item.sql === null ? "no query" : `${item.row_count} ${item.row_count === 1 ? "row" : "rows"}`}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

export function AnalyticsView() {
  const canQuery = useCan("analytics:query");
  return (
    <Page
      title="Analytics"
      description="Ask about customers, accounts and transactions. Atlas writes a SQL query, checks it, and runs it on your organization's data."
    >
      {canQuery ? (
        <Analytics />
      ) : (
        <Locked title="Not available for your role">
          Your role cannot query the data. Ask an admin or the owner of your organization.
        </Locked>
      )}
    </Page>
  );
}
