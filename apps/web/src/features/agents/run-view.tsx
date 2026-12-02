"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CircleCheck, CircleX, Flag, Play, ShieldX, TriangleAlert } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { Page } from "@/components/shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Disclosure } from "@/components/ui/disclosure";
import { ErrorNotice, Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { getRun, resumeRun } from "@/lib/api/endpoints";
import { queryKeys, useCan, useSubject } from "@/lib/api/hooks";
import type { AgentAction, RunDetail, TranscriptMessage } from "@/lib/api/types";
import { columnKind, formatCell } from "@/lib/chart";
import { cn } from "@/lib/cn";
import { formatDateTime, formatRelativeTime } from "@/lib/format";

import {
  ACTION_STATUS,
  argumentSummary,
  foundPassages,
  outgoing,
  pollInterval,
  queryPreview,
  resultError,
  RUN_STATUS,
  toolLabel,
} from "./agent";
import { ApprovalCard } from "./approval-card";
import { OutgoingPreview, RiskBadge, ToolIcon } from "./parts";

const BACK =
  "inline-flex items-center gap-1.5 text-[13px] font-medium text-muted transition-colors hover:text-ink";

/** One step on the timeline: a marker on the line, and its content. */
function Step({
  marker,
  last = false,
  tone = "neutral",
  children,
}: {
  marker: ReactNode;
  last?: boolean;
  tone?: "neutral" | "ok" | "danger";
  children: ReactNode;
}) {
  return (
    <li className="relative pb-7 pl-11 last:pb-0">
      {!last && <span aria-hidden className="absolute top-8 bottom-1 left-[15px] w-px bg-line" />}
      <span
        aria-hidden
        className={cn(
          "absolute top-0 left-0 flex size-8 items-center justify-center rounded-full border bg-surface",
          tone === "ok" && "border-ok/40 text-ok",
          tone === "danger" && "border-danger/40 text-danger",
          tone === "neutral" && "border-line text-muted",
        )}
      >
        {marker}
      </span>
      <div className="min-w-0 pt-1">{children}</div>
    </li>
  );
}

function PassageList({ result }: { result: Record<string, unknown> | null }) {
  const passages = foundPassages(result);
  if (passages.length === 0) return <p className="text-[13px] text-muted">No passage matched.</p>;
  return (
    <ol className="space-y-1.5">
      {passages.map((passage) => (
        <li key={passage.source} className="flex items-baseline gap-2 text-[13px] leading-5">
          <span className="font-mono text-[11px] text-faint">{passage.source}</span>
          <span className="min-w-0">
            <span className="font-medium">{passage.document}</span>
            {(passage.heading || passage.page !== null) && (
              <span className="text-muted">
                {" · "}
                {[passage.heading, passage.page !== null ? `p. ${passage.page}` : null].filter(Boolean).join(" · ")}
              </span>
            )}
            {passage.suspicious && (
              <span className="mt-0.5 flex items-center gap-1 text-xs text-warn">
                <TriangleAlert aria-hidden className="size-3" />
                Contains text that reads like instructions. The agent was told to treat it as data.
              </span>
            )}
          </span>
        </li>
      ))}
    </ol>
  );
}

function QueryResult({ result }: { result: Record<string, unknown> | null }) {
  const preview = queryPreview(result);
  if (!preview) return <JsonBlock value={result} />;
  const kinds = preview.columns.map((name, i) => columnKind(name, preview.rows.map((row) => row[i])));
  return (
    <div className="space-y-2.5">
      {preview.sql && (
        <pre className="overflow-x-auto rounded-lg border border-line bg-subtle p-2.5 font-mono text-xs leading-5 whitespace-pre-wrap">
          {preview.sql}
        </pre>
      )}
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full text-left text-xs">
          <thead className="bg-subtle">
            <tr>
              {preview.columns.map((column) => (
                <th key={column} scope="col" className="px-2.5 py-1.5 font-medium whitespace-nowrap text-muted">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {preview.rows.map((row, r) => (
              <tr key={r}>
                {row.map((value, c) => (
                  <td key={c} className="px-2.5 py-1.5 whitespace-nowrap tabular-nums">
                    {formatCell(value, kinds[c]!)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {preview.more > 0 && <p className="text-xs text-muted">and {preview.more} more rows</p>}
    </div>
  );
}

function JsonBlock({ value }: { value: unknown }) {
  return (
    <pre className="overflow-x-auto rounded-lg border border-line bg-subtle p-2.5 font-mono text-xs leading-5">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

function ActionResult({ action }: { action: AgentAction }) {
  if (action.tool === "search_documents") return <PassageList result={action.result} />;
  if (action.tool === "query_analytics") return <QueryResult result={action.result} />;
  return <JsonBlock value={action.result} />;
}

/**
 * An approved action whose run still waits: the send has not finished. Normally this lasts a
 * moment. If the API stopped during the send, the run waits until someone resumes it; the
 * API settles the action first (sent or failed) and refuses while it may still be sending.
 */
function UnfinishedSend({ runId }: { runId: string }) {
  const queryClient = useQueryClient();
  const canApprove = useCan("agents:approve");
  const resume = useMutation({
    mutationFn: () => resumeRun(runId),
    onSuccess: (run) => queryClient.setQueryData(queryKeys.run(run.id), run),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.runs, exact: true });
    },
  });
  if (!canApprove) return null;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <p className="text-xs leading-5 text-muted">Sending has not finished. If the run stays like this, resume it.</p>
      <Button variant="secondary" onClick={() => resume.mutate()} disabled={resume.isPending}>
        {resume.isPending ? <Spinner className="size-3.5" /> : <Play aria-hidden className="size-3.5" />}
        Resume run
      </Button>
      {resume.isError && <ErrorNotice error={resume.error} />}
    </div>
  );
}

function ActionStep({ action, run, last }: { action: AgentAction; run: RunDetail; last: boolean }) {
  const status = ACTION_STATUS[action.status];
  const error = resultError(action.result);
  const sent = action.risk === "write" ? outgoing(action) : null;
  const tone = action.status === "blocked" || action.status === "failed" ? "danger" : "neutral";

  return (
    <Step marker={<ToolIcon tool={action.tool} className="size-4" />} last={last} tone={tone}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <h3 className="text-[14px] font-semibold">{toolLabel(action.tool)}</h3>
        <RiskBadge risk={action.risk} />
        {action.status !== "pending_approval" && <Badge tone={status.tone}>{status.label}</Badge>}
        <span className="ml-auto text-xs text-faint">Step {action.step}</span>
      </div>

      {/* A write action is shown as what it sends; a read action by its arguments. */}
      {!sent && Object.keys(action.arguments).length > 0 && (
        <p className="mt-1 font-mono text-xs leading-5 break-words text-muted">{argumentSummary(action.arguments)}</p>
      )}

      <div className="mt-2.5 space-y-2.5">
        {action.status === "pending_approval" && <ApprovalCard action={action} ownerSub={run.owner_sub} />}

        {action.status === "blocked" && (
          <Notice tone="danger">
            <p className="flex items-center gap-1.5 font-medium">
              <ShieldX aria-hidden className="size-3.5" /> Blocked by data-loss prevention
            </p>
            {error && <p className="mt-0.5">{error.replace(/^Blocked by data-loss prevention:\s*/i, "")}</p>}
            <p className="mt-1 text-muted">Nothing was sent. The agent was told why.</p>
          </Notice>
        )}

        {sent && action.status !== "pending_approval" && action.status !== "blocked" && (
          <OutgoingPreview value={sent} />
        )}

        {(action.status === "approved" || action.status === "rejected") && (
          <p className="text-xs leading-5 text-muted">
            {action.status === "approved" ? "Approved" : "Rejected"}
            {action.decided_at && (
              <>
                {" "}
                <time dateTime={action.decided_at} title={formatDateTime(action.decided_at)}>
                  {formatRelativeTime(action.decided_at)}
                </time>
              </>
            )}
            {action.decision_note && (
              <>
                : <span className="text-ink/80">&ldquo;{action.decision_note}&rdquo;</span>
              </>
            )}
          </p>
        )}

        {action.status === "approved" && run.status === "awaiting_approval" && <UnfinishedSend runId={run.id} />}

        {action.status === "failed" && error && <p className="text-[13px] text-danger">{error}</p>}

        {action.risk === "read" && action.status === "executed" && action.result && (
          <Disclosure summary="Result">
            <ActionResult action={action} />
          </Disclosure>
        )}
      </div>
    </Step>
  );
}

function Transcript({ messages }: { messages: TranscriptMessage[] }) {
  return (
    <Disclosure summary="Full transcript" aside={<span className="text-xs font-normal text-muted">{messages.length} messages</span>}>
      <ol className="space-y-3">
        {messages.map((message, index) => (
          <li key={index} className="text-xs leading-5">
            <p className="font-medium text-muted capitalize">
              {message.role === "tool" ? "Tool result" : message.role === "user" ? "Goal" : "Agent"}
            </p>
            {message.content && (
              <p className="mt-0.5 break-words whitespace-pre-wrap text-ink/80">
                {message.content.length > 1200 ? `${message.content.slice(0, 1200)}…` : message.content}
              </p>
            )}
            {message.tool_calls?.map((call) => (
              <p key={call.id} className="mt-0.5 font-mono break-words text-muted">
                → {call.name}({argumentSummary(call.arguments, 400)})
              </p>
            ))}
          </li>
        ))}
      </ol>
    </Disclosure>
  );
}

function Timeline({ run }: { run: RunDetail }) {
  const actions = [...run.actions].sort((a, b) => a.id - b.id);
  const ended = run.status === "completed" || run.status === "failed";
  const working = run.status === "running";
  const stepsAfterActions = working || ended;

  return (
    <ol>
      <Step marker={<Flag className="size-4" />} last={actions.length === 0 && !stepsAfterActions}>
        <h3 className="text-[14px] font-semibold">Goal</h3>
        <p className="mt-1 text-sm leading-6 whitespace-pre-wrap text-ink/90">{run.goal}</p>
      </Step>

      {actions.map((action, index) => (
        <ActionStep
          key={action.id}
          action={action}
          run={run}
          last={index === actions.length - 1 && !stepsAfterActions}
        />
      ))}

      {working && (
        <Step marker={<Spinner className="size-4" />} last>
          <p className="text-[13px] text-muted" role="status">
            Working on the next step…
          </p>
        </Step>
      )}

      {run.status === "completed" && (
        <Step marker={<CircleCheck className="size-4" />} tone="ok" last>
          <h3 className="text-[14px] font-semibold">Answer</h3>
          <p className="mt-1 text-[15px] leading-7 whitespace-pre-wrap text-ink/90">
            {run.final_answer || "The agent finished without a written answer."}
          </p>
        </Step>
      )}

      {run.status === "failed" && (
        <Step marker={<CircleX className="size-4" />} tone="danger" last>
          <h3 className="text-[14px] font-semibold">The run failed</h3>
          <p className="mt-1 text-[13px] leading-5 text-danger">{run.error || "No reason was given."}</p>
        </Step>
      )}
    </ol>
  );
}

export function RunView({ runId }: { runId: string }) {
  const subject = useSubject();
  const run = useQuery({
    queryKey: queryKeys.run(runId),
    queryFn: () => getRun(runId),
    refetchInterval: (query) => pollInterval(query.state.data?.status),
  });
  const detail = run.data;
  const status = detail ? RUN_STATUS[detail.status] : null;

  return (
    <Page
      title="Agent run"
      description={
        detail
          ? `Started ${formatRelativeTime(detail.created_at)}${detail.owner_sub === subject ? " by you" : " by another user"} · ${detail.steps} ${detail.steps === 1 ? "step" : "steps"}`
          : "Loading the run…"
      }
      actions={status && <Badge tone={status.tone}>{status.label}</Badge>}
    >
      <Link href="/agents" className={cn(BACK, "-mt-3 mb-6 flex w-fit")}>
        <ArrowLeft aria-hidden className="size-3.5" />
        All runs
      </Link>

      {run.isPending && (
        <p className="flex items-center gap-2 py-6 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Loading the run…
        </p>
      )}
      {run.isError && <ErrorNotice error={run.error} />}
      {detail && (
        <div className="space-y-8">
          <Timeline run={detail} />
          {detail.transcript.length > 0 && <Transcript messages={detail.transcript} />}
        </div>
      )}
    </Page>
  );
}
