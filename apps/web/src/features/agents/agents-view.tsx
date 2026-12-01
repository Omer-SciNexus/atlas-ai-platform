"use client";

import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Play } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { Page } from "@/components/shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Disclosure } from "@/components/ui/disclosure";
import { Locked } from "@/components/ui/locked";
import { ErrorNotice, Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { listAgentTools, listRuns, startRun } from "@/lib/api/endpoints";
import { queryKeys, useApprovals, useCan, useSubject } from "@/lib/api/hooks";
import { formatDateTime, formatRelativeTime } from "@/lib/format";

import { outgoing, RUN_STATUS, toolLabel } from "./agent";
import { RiskBadge, ToolIcon } from "./parts";
import { RunView } from "./run-view";

/** The API accepts goals of 3 to 2,000 characters. */
const MIN_CHARS = 3;
const MAX_CHARS = 2000;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const EXAMPLES = [
  "Find our policy on wire transfers over $10,000 and summarize the approval steps",
  "Check how many transactions were flagged last month and draft a Slack message to #risk-ops with the numbers",
  "Summarize Q3 results from our reports and add a CRM note for Harbor Logistics",
];

/** Names the run that is being started, so a page that was left and opened again can find it. */
const START_RUN = ["start-run"] as const;

const SECTION_TITLE = "text-[13px] font-semibold";
const ROW =
  "flex items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-subtle/70";

function Tools() {
  const tools = useQuery({ queryKey: queryKeys.agentTools, queryFn: listAgentTools, staleTime: Infinity });
  return (
    <Disclosure summary="What the agent can do">
      {tools.isPending && (
        <p className="flex items-center gap-2 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Loading…
        </p>
      )}
      {tools.isError && <ErrorNotice error={tools.error} />}
      {tools.isSuccess && (
        <ul className="space-y-3">
          {tools.data.map((tool) => (
            <li key={tool.name} className="flex items-start gap-3">
              <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md border border-line bg-subtle">
                <ToolIcon tool={tool.name} className="size-3.5 text-muted" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="flex flex-wrap items-center gap-2 text-[13px] font-medium">
                  {toolLabel(tool.name)} <RiskBadge risk={tool.risk} />
                </p>
                <p className="mt-0.5 text-xs leading-5 text-muted">{tool.description}</p>
              </div>
            </li>
          ))}
        </ul>
      )}
      <p className="mt-3 text-xs leading-5 text-muted">
        Outgoing text is checked for personal data. Card, social security and bank account numbers
        are blocked; other findings are shown to the approver.
      </p>
    </Disclosure>
  );
}

/** Seconds since `startedAt` (a time in ms); a long synchronous call needs a sign of life. */
function useElapsed(startedAt: number | null): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (startedAt === null) return;
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => {
      clearInterval(timer);
      setSeconds(0);
    };
  }, [startedAt]);
  return seconds;
}

function GoalComposer() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [goal, setGoal] = useState("");
  // These callbacks run even when the page was left before the run started.
  const start = useMutation({
    mutationKey: START_RUN,
    mutationFn: startRun,
    onSuccess: (run) => queryClient.setQueryData(queryKeys.run(run.id), run),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.runs, exact: true });
      void queryClient.invalidateQueries({ queryKey: queryKeys.approvals });
    },
  });
  // A run started before the page was left and opened again is still on its way. Showing it
  // keeps the user from starting the same run twice.
  const starting = useMutationState({
    filters: { mutationKey: START_RUN, status: "pending" },
    select: (mutation) => ({
      goal: typeof mutation.state.variables === "string" ? mutation.state.variables : "",
      startedAt: mutation.state.submittedAt,
    }),
  }).at(-1);
  const elapsed = useElapsed(starting?.startedAt ?? null);
  const text = goal.trim();
  const valid = text.length >= MIN_CHARS && text.length <= MAX_CHARS;

  if (starting) {
    return (
      <div className="rounded-xl border border-line bg-subtle px-4 py-5" role="status">
        <p className="text-[15px] leading-6 font-medium">{starting.goal}</p>
        <p className="mt-2.5 flex items-center gap-2 text-[13px] text-muted">
          <Spinner className="size-3.5" /> The agent is working · {elapsed} s
        </p>
        <p className="mt-1.5 text-xs leading-5 text-muted">
          It searches, reads and decides what to do next. This can take up to a minute. A write
          action stops the run until someone approves it.
        </p>
      </div>
    );
  }

  return (
    <div>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!valid) return;
          // Only while this page is still open: a page that was left must not pull the user back.
          start.mutate(text, {
            onSuccess: (run) => {
              setGoal("");
              router.push(`/agents?run=${run.id}`);
            },
          });
        }}
        className="rounded-xl border border-line-strong bg-surface shadow-pop transition-colors focus-within:border-ink/45"
      >
        <label htmlFor="goal" className="sr-only">
          Goal
        </label>
        <textarea
          id="goal"
          rows={3}
          value={goal}
          maxLength={MAX_CHARS}
          onChange={(event) => setGoal(event.target.value)}
          placeholder="Give the agent a goal, for example: find a policy and summarize it"
          className="block w-full resize-none bg-transparent px-4 pt-3.5 text-[15px] leading-6 outline-none placeholder:text-faint"
        />
        <div className="flex items-center justify-between gap-3 py-2 pr-2 pl-4">
          <p className="text-xs text-faint">Read steps run on their own. Write steps wait for approval.</p>
          <Button type="submit" disabled={!valid}>
            <Play aria-hidden className="size-3.5" />
            Start
          </Button>
        </div>
      </form>
      <ul aria-label="Example goals" className="mt-3 flex flex-col gap-1.5 sm:flex-row sm:flex-wrap">
        {EXAMPLES.map((example) => (
          <li key={example} className="min-w-0">
            <button
              type="button"
              onClick={() => setGoal(example)}
              title={example}
              className="w-full truncate rounded-full border border-line bg-surface px-3 py-1 text-left text-xs text-muted transition-colors hover:border-line-strong hover:text-ink sm:max-w-[26rem]"
            >
              {example}
            </button>
          </li>
        ))}
      </ul>
      {start.isError && <ErrorNotice error={start.error} className="mt-4" />}
    </div>
  );
}

/** Actions across the organization that wait for a decision. Shown to approvers only. */
function Approvals() {
  const approvals = useApprovals();
  const items = approvals.data ?? [];
  if (approvals.isPending) return null;
  if (approvals.isError) return <ErrorNotice error={approvals.error} />;

  return (
    <section aria-labelledby="approvals-title">
      <h2 id="approvals-title" className={`${SECTION_TITLE} flex items-center gap-2`}>
        Waiting for approval
        {items.length > 0 && <Badge tone="warn">{items.length}</Badge>}
      </h2>
      {items.length === 0 ? (
        <p className="mt-2 text-[13px] text-muted">Nothing is waiting for a decision.</p>
      ) : (
        <ul className="mt-2.5 divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
          {items.map((action) => {
            const target = outgoing(action);
            return (
              <li key={action.id}>
                <Link href={`/agents?run=${action.run_id}`} className={ROW}>
                  <span className="flex size-7 shrink-0 items-center justify-center rounded-md border border-line bg-subtle">
                    <ToolIcon tool={action.tool} className="size-3.5 text-muted" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-medium">
                      {toolLabel(action.tool)}
                      {target && (
                        <span className="font-normal text-muted">
                          {" · "}
                          {target.kind === "slack" ? target.channel : target.company}
                        </span>
                      )}
                    </span>
                    <time
                      dateTime={action.created_at}
                      title={formatDateTime(action.created_at)}
                      className="text-xs text-muted"
                    >
                      Waiting since {formatRelativeTime(action.created_at)}
                    </time>
                  </span>
                  <span className="shrink-0 text-xs font-medium text-muted">Review</span>
                  <ChevronRight aria-hidden className="size-4 shrink-0 text-faint" />
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function Runs() {
  const subject = useSubject();
  const canApprove = useCan("agents:approve");
  const runs = useQuery({
    queryKey: queryKeys.runs,
    queryFn: listRuns,
    // A run that is still working changes status on its own.
    refetchInterval: (query) => (query.state.data?.some((run) => run.status === "running") ? 3000 : false),
  });
  const items = runs.data ?? [];

  return (
    <section aria-labelledby="runs-title">
      <h2 id="runs-title" className={SECTION_TITLE}>
        {canApprove ? "Runs in your organization" : "Your runs"}
      </h2>
      {runs.isPending && (
        <p className="mt-2 flex items-center gap-2 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Loading runs…
        </p>
      )}
      {runs.isError && <ErrorNotice error={runs.error} className="mt-2.5" />}
      {runs.isSuccess && items.length === 0 && (
        <Notice className="mt-2.5">No runs yet. Give the agent a goal above.</Notice>
      )}
      {items.length > 0 && (
        <ul className="mt-2.5 divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
          {items.map((run) => {
            const status = RUN_STATUS[run.status];
            return (
              <li key={run.id}>
                <Link href={`/agents?run=${run.id}`} className={ROW}>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-medium" title={run.goal}>
                      {run.goal}
                    </span>
                    <span className="text-xs text-muted">
                      <time dateTime={run.created_at} title={formatDateTime(run.created_at)}>
                        {formatRelativeTime(run.created_at)}
                      </time>
                      {" · "}
                      {run.steps} {run.steps === 1 ? "step" : "steps"}
                      {canApprove && run.owner_sub !== subject && " · another user"}
                    </span>
                  </span>
                  <Badge
                    tone={status.tone}
                    icon={run.status === "running" ? <Spinner className="size-3 text-muted" /> : undefined}
                  >
                    {status.label}
                  </Badge>
                  <ChevronRight aria-hidden className="size-4 shrink-0 text-faint" />
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function AgentsHome() {
  const canApprove = useCan("agents:approve");
  return (
    <Page
      title="Agents"
      description="Give the agent a goal. It searches documents and data on its own; anything it sends out waits for a person."
    >
      <div className="space-y-8">
        <div className="space-y-4">
          <GoalComposer />
          <Tools />
        </div>
        {canApprove && <Approvals />}
        <Runs />
      </div>
    </Page>
  );
}

export function AgentsView() {
  const canRun = useCan("agents:run");
  const runId = useSearchParams().get("run");

  if (!canRun) {
    return (
      <Page title="Agents" description="Agents work toward a goal with tools, and ask before they send anything.">
        <Locked title="Not available for your role">
          Viewers cannot run agents. Ask an admin to give you the editor role.
        </Locked>
      </Page>
    );
  }
  if (runId !== null) {
    if (UUID.test(runId)) return <RunView runId={runId} />;
    return (
      <Page title="Agent run" description="This address does not point to a run.">
        <Notice tone="warn">
          The run was not found. <Link href="/agents" className="font-medium underline underline-offset-2">See all runs</Link>
        </Notice>
      </Page>
    );
  }
  return <AgentsHome />;
}
