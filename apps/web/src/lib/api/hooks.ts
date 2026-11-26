"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";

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

function isBeingIngested(pages: DocumentPage[] | undefined): boolean {
  return (
    pages?.some((page) =>
      page.items.some((d) => d.status === "pending" || d.status === "processing"),
    ) ?? false
  );
}

export function useDocuments() {
  return useInfiniteQuery({
    queryKey: queryKeys.documents,
    queryFn: ({ pageParam }) => listDocuments(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    // Ingestion runs in the worker, so poll while a document is on its way to "ready".
    refetchInterval: (query) => (isBeingIngested(query.state.data?.pages) ? 2000 : false),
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
