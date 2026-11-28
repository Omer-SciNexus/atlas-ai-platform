"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronRight, Lock } from "lucide-react";
import { useState } from "react";

import { Page } from "@/components/shell";
import { Button } from "@/components/ui/button";
import { ErrorNotice, Notice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { AUDIT_PAGE_SIZE, listAuditEvents } from "@/lib/api/endpoints";
import { queryKeys, useCan } from "@/lib/api/hooks";
import type { AuditEvent } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { formatDateTime } from "@/lib/format";

import { actionLabel, actorLabel, isFailure, isSystemActor } from "./labels";

/** The column widths, shared by the header and the rows so they line up. */
const TIME_COLUMN = "hidden w-44 shrink-0 sm:block";
const ACTOR_COLUMN = "max-w-32 shrink-0 truncate text-right sm:w-32";

function Field({ label, value }: { label: string; value: string | null }) {
  if (!value) return null;
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="mt-0.5 font-mono text-xs break-all">{value}</dd>
    </div>
  );
}

function EventRow({ event }: { event: AuditEvent }) {
  const [open, setOpen] = useState(false);
  const hasDetails = Object.keys(event.details).length > 0;
  const failed = isFailure(event.action);
  const resource = event.resource_type
    ? `${event.resource_type}${event.resource_id ? ` ${event.resource_id}` : ""}`
    : null;

  return (
    <li>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className={cn(
          "flex w-full items-center gap-3 py-2.5 pr-4 pl-3 text-left text-[13px] transition-colors hover:bg-subtle/70",
          open && "bg-subtle/70",
        )}
      >
        <ChevronRight
          aria-hidden
          className={cn("size-3.5 shrink-0 text-faint transition-transform", open && "rotate-90")}
        />
        <time
          dateTime={event.occurred_at}
          className={cn(TIME_COLUMN, "font-mono text-xs text-muted tabular-nums")}
        >
          {formatDateTime(event.occurred_at)}
        </time>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline gap-2.5">
            <span className={cn("truncate font-medium", failed && "text-danger")}>
              {actionLabel(event.action)}
            </span>
            <span className="hidden shrink-0 font-mono text-xs text-muted md:inline">
              {event.action}
            </span>
          </span>
          {/* On a narrow screen the time column is gone, so the time sits under the event. */}
          <span className="mt-0.5 block truncate font-mono text-xs text-muted sm:hidden">
            {formatDateTime(event.occurred_at)}
          </span>
        </span>
        <span className={cn(ACTOR_COLUMN, isSystemActor(event) ? "font-mono text-xs text-muted" : "text-muted")}>
          {actorLabel(event)}
        </span>
      </button>
      {open && (
        <div className="space-y-3 border-t border-line bg-subtle/70 py-3.5 pr-4 pl-[2.375rem]">
          <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
            <Field label="When" value={formatDateTime(event.occurred_at)} />
            <Field label="Action" value={event.action} />
            <Field label="Resource" value={resource} />
            <Field label="Subject" value={event.actor_subject} />
            <Field label="Request" value={event.request_id} />
          </dl>
          {hasDetails && (
            <pre className="overflow-x-auto rounded-lg border border-line bg-surface p-3 font-mono text-xs leading-5">
              {JSON.stringify(event.details, null, 2)}
            </pre>
          )}
        </div>
      )}
    </li>
  );
}

function AuditEvents() {
  const events = useInfiniteQuery({
    queryKey: queryKeys.audit,
    queryFn: ({ pageParam }) => listAuditEvents(pageParam),
    initialPageParam: null as number | null,
    // A full page means there may be older events; ask for those before its last id.
    getNextPageParam: (last) =>
      last.length === AUDIT_PAGE_SIZE ? (last.at(-1)?.id ?? undefined) : undefined,
  });
  const items = events.data?.pages.flat() ?? [];

  if (events.isPending) {
    return (
      <p className="flex items-center gap-2 py-10 text-[13px] text-muted" role="status">
        <Spinner className="size-3.5" /> Loading events…
      </p>
    );
  }
  if (events.isError) return <ErrorNotice error={events.error} />;
  if (items.length === 0) return <Notice>Nothing has been recorded yet.</Notice>;

  return (
    <>
      <div className="overflow-hidden rounded-xl border border-line bg-surface">
        <div
          aria-hidden
          className="flex h-9 items-center gap-3 border-b border-line bg-subtle/60 pr-4 pl-3 text-xs font-medium text-muted"
        >
          <span className="w-3.5 shrink-0" />
          <span className={TIME_COLUMN}>Time</span>
          <span className="flex-1">Event</span>
          <span className={ACTOR_COLUMN}>Actor</span>
        </div>
        <ul className="divide-y divide-line">
          {items.map((event) => (
            <EventRow key={event.id} event={event} />
          ))}
        </ul>
      </div>
      {events.hasNextPage && (
        <div className="mt-4 flex justify-center">
          <Button
            variant="secondary"
            onClick={() => void events.fetchNextPage()}
            disabled={events.isFetchingNextPage}
          >
            {events.isFetchingNextPage && <Spinner className="size-3.5" />}
            Show older events
          </Button>
        </div>
      )}
    </>
  );
}

export function AuditView() {
  const canRead = useCan("audit:read");
  return (
    <Page
      title="Audit log"
      description="What happened in your organization, newest first. Entries cannot be changed or removed."
    >
      {canRead ? (
        <AuditEvents />
      ) : (
        <div className="flex flex-col items-center rounded-xl border border-line px-6 py-14 text-center">
          <Lock aria-hidden className="size-5 text-faint" />
          <p className="mt-3 text-sm font-medium">Admins only</p>
          <p className="mt-1 max-w-sm text-[13px] leading-5 text-muted">
            Your role cannot read the audit log. Ask an admin or the owner of your organization.
          </p>
        </div>
      )}
    </Page>
  );
}
