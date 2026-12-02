"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Hourglass, X } from "lucide-react";
import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { ErrorNotice, Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { ApiError } from "@/lib/api/client";
import { decideAction } from "@/lib/api/endpoints";
import { queryKeys, useCan, useSubject } from "@/lib/api/hooks";
import type { AgentAction } from "@/lib/api/types";

import { argumentSummary, decisionBlocker, dlpWarnings, outgoing } from "./agent";
import { OutgoingPreview } from "./parts";

const MAX_NOTE_CHARS = 500;

/**
 * A write action waiting for a person. It shows exactly what would be sent and any personal
 * data found in it. Approving sends it; rejecting tells the agent why. Either way the run
 * then continues, which can take a while.
 */
export function ApprovalCard({ action, ownerSub }: { action: AgentAction; ownerSub: string }) {
  const queryClient = useQueryClient();
  const canApprove = useCan("agents:approve");
  const subject = useSubject();
  const [note, setNote] = useState("");
  const noteId = useId();
  const blocker = decisionBlocker({ canApprove, subject, ownerSub });
  const preview = outgoing(action);
  const warnings = dlpWarnings(action.dlp);

  const decide = useMutation({
    mutationFn: (approve: boolean) => decideAction(action.run_id, action.id, approve, note),
    onSuccess: (run) => queryClient.setQueryData(queryKeys.run(run.id), run),
    onError: (error) => {
      // Someone else decided first: show the run as it is now.
      if (error instanceof ApiError && error.status === 409) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.run(action.run_id) });
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.runs, exact: true });
      void queryClient.invalidateQueries({ queryKey: queryKeys.approvals });
    },
  });

  return (
    <div className="rounded-xl border border-line-strong bg-subtle/60 p-3.5 shadow-pop">
      <p className="flex items-center gap-2 text-[13px] font-semibold">
        <Hourglass aria-hidden className="size-4 text-warn" />
        Waiting for approval
      </p>
      <p className="mt-1 text-[13px] leading-5 text-muted">Nothing has been sent. If approved, this is sent:</p>
      {action.approver_note && <p className="mt-1 text-[13px] leading-5 text-muted">{action.approver_note}</p>}

      <div className="mt-3">
        {preview ? (
          <OutgoingPreview value={preview} />
        ) : (
          <pre className="overflow-x-auto rounded-lg border border-line bg-surface p-3 font-mono text-xs">
            {argumentSummary(action.arguments, 2000)}
          </pre>
        )}
      </div>

      {warnings.length > 0 && (
        <Notice tone="warn" className="mt-3">
          <p className="font-medium">Personal data in the text</p>
          <ul className="mt-0.5">
            {warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Notice>
      )}

      {blocker ? (
        <p className="mt-3 text-[13px] leading-5 text-muted">{blocker}</p>
      ) : (
        <div className="mt-3">
          <label htmlFor={noteId} className="text-xs font-medium text-muted">
            Note (optional)
          </label>
          <textarea
            id={noteId}
            rows={2}
            value={note}
            maxLength={MAX_NOTE_CHARS}
            disabled={decide.isPending}
            onChange={(event) => setNote(event.target.value)}
            placeholder="Why, or what to change. The agent reads it."
            className="mt-1 block w-full resize-y rounded-lg border border-line-strong bg-surface px-3 py-2 text-[13px] leading-5 outline-none placeholder:text-faint focus:border-ink/45"
          />
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button
          onClick={() => decide.mutate(true)}
          disabled={blocker !== null || decide.isPending}
          title={blocker ?? undefined}
        >
          {decide.isPending && decide.variables ? <Spinner className="size-3.5" /> : <Check aria-hidden className="size-3.5" />}
          Approve and send
        </Button>
        <Button
          variant="secondary"
          onClick={() => decide.mutate(false)}
          disabled={blocker !== null || decide.isPending}
          title={blocker ?? undefined}
        >
          {decide.isPending && !decide.variables ? <Spinner className="size-3.5" /> : <X aria-hidden className="size-3.5" />}
          Reject
        </Button>
        {decide.isPending && (
          <span className="text-xs text-muted" role="status">
            Saving your decision. The agent then continues; this can take up to a minute.
          </span>
        )}
      </div>

      {decide.isError && <ErrorNotice error={decide.error} className="mt-3" />}
    </div>
  );
}
