"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useRef } from "react";

import { useAuth } from "@/lib/auth/auth-provider";

import { getMe, listApprovals, listConversations, listDocuments } from "./endpoints";
import type { DocumentPage, Permission, SearchMode } from "./types";

export const queryKeys = {
  me: ["me"] as const,
  documents: ["documents"] as const,
  search: (query: string, mode: SearchMode) => ["search", query, mode] as const,
  audit: ["audit-events"] as const,
  conversations: ["conversations"] as const,
  analyticsSchema: ["analytics-schema"] as const,
  agentTools: ["agent-tools"] as const,
  runs: ["agent-runs"] as const,
  run: (id: string) => ["agent-runs", id] as const,
  approvals: ["agent-approvals"] as const,
  usage: (days: number) => ["usage", days] as const,
};

export function useMe() {
  return useQuery({ queryKey: queryKeys.me, queryFn: getMe, staleTime: 5 * 60_000 });
}

/**
 * Whether the signed-in user has a permission. This only decides what the page offers;
 * the API checks the permission again on every request.
 */
export function useCan(permission: Permission): boolean {
  return useMe().data?.permissions.includes(permission) ?? false;
}

/**
 * The signed-in user's subject (`sub`) at the identity provider. The API records runs by
 * this id, and `/v1/me` does not return it, so it is read from the ID token.
 */
export function useSubject(): string | null {
  const auth = useAuth();
  return auth.status === "signedIn" ? auth.user.profile.sub : null;
}

/**
 * The documents on their way to "ready" and the step each is at, as one string; empty when
 * there are none. When it changes, ingestion has moved on.
 */
export function ingestionProgress(pages: DocumentPage[] | undefined): string {
  return (pages ?? [])
    .flatMap((page) => page.items)
    .filter((d) => d.status === "pending" || d.status === "processing")
    .map((d) => `${d.id}:${d.status}`)
    .join(",");
}

const POLL_FIRST_MS = 2000;
const POLL_MAX_MS = 30_000;
/** Ingestion that has not moved for this long is stuck. Opening the page again starts over. */
const POLL_GIVE_UP_MS = 10 * 60_000;

/**
 * How long to wait before asking again: 2 s, then 1.5 times longer after each poll that found
 * no change, up to 30 s. False stops polling after 10 minutes without a change.
 */
export function pollDelay(pollsWithoutChange: number, msWithoutChange: number): number | false {
  if (msWithoutChange >= POLL_GIVE_UP_MS) return false;
  return Math.min(POLL_FIRST_MS * 1.5 ** Math.max(0, pollsWithoutChange), POLL_MAX_MS);
}

export function useDocuments() {
  // The progress at the last change, with the poll count and time it was first seen.
  const lastChange = useRef<{ progress: string; count: number; at: number } | null>(null);
  return useInfiniteQuery({
    queryKey: queryKeys.documents,
    queryFn: ({ pageParam }) => listDocuments(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    // Ingestion runs in the worker, so poll while a document is on its way to "ready".
    refetchInterval: (query) => {
      const progress = ingestionProgress(query.state.data?.pages);
      if (!progress) {
        lastChange.current = null;
        return false;
      }
      const { dataUpdateCount, dataUpdatedAt } = query.state;
      if (lastChange.current?.progress !== progress) {
        lastChange.current = { progress, count: dataUpdateCount, at: dataUpdatedAt };
      }
      return pollDelay(dataUpdateCount - lastChange.current.count, dataUpdatedAt - lastChange.current.at);
    },
  });
}

export function useConversations() {
  return useQuery({ queryKey: queryKeys.conversations, queryFn: listConversations });
}

/** Actions waiting for a decision. Only asked for when the user can approve. */
export function useApprovals() {
  const canApprove = useCan("agents:approve");
  return useQuery({
    queryKey: queryKeys.approvals,
    queryFn: listApprovals,
    enabled: canApprove,
    // Other people's runs file new actions, so check now and then.
    refetchInterval: 30_000,
  });
}
