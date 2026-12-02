import { apiFetch, apiJson, ApiError, jsonBody } from "./client";
import { parseSse, type SseMessage } from "./sse";
import type {
  AgentAction,
  AgentTool,
  AnalyticsResult,
  AskEvent,
  AtlasDocument,
  AuditEvent,
  Citation,
  Conversation,
  ConversationDetail,
  DocumentPage,
  Me,
  RunDetail,
  RunSummary,
  SchemaTable,
  SearchMode,
  SearchResult,
  Source,
  Usage,
  UsageReport,
} from "./types";
import { MAX_SEGMENTS } from "./types";

export function getMe(): Promise<Me> {
  return apiJson<Me>("/v1/me");
}

export function listDocuments(cursor: string | null): Promise<DocumentPage> {
  const query = new URLSearchParams({ limit: "20" });
  if (cursor) query.set("cursor", cursor);
  return apiJson<DocumentPage>(`/v1/documents?${query}`);
}

export interface UploadResult {
  document: AtlasDocument;
  /** False when the same file was already uploaded; the existing document is returned. */
  created: boolean;
}

export async function uploadDocument(file: File): Promise<UploadResult> {
  const form = new FormData();
  form.append("file", file);
  const response = await apiFetch("/v1/documents", { method: "POST", body: form });
  return { document: (await response.json()) as AtlasDocument, created: response.status === 201 };
}

export async function deleteDocument(id: string): Promise<void> {
  await apiFetch(`/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function searchPassages(
  query: string,
  mode: SearchMode,
  signal?: AbortSignal,
): Promise<SearchResult> {
  return apiJson<SearchResult>("/v1/search", { ...jsonBody({ query, mode }), signal });
}

export const AUDIT_PAGE_SIZE = 50;

export function listAuditEvents(before: number | null): Promise<AuditEvent[]> {
  const query = new URLSearchParams({ limit: String(AUDIT_PAGE_SIZE) });
  if (before !== null) query.set("before", String(before));
  return apiJson<AuditEvent[]>(`/v1/audit-events?${query}`);
}

// ---- Conversations ----------------------------------------------------------------------

export function listConversations(): Promise<Conversation[]> {
  return apiJson<Conversation[]>("/v1/conversations?limit=30");
}

export function getConversation(id: string, signal?: AbortSignal): Promise<ConversationDetail> {
  return apiJson<ConversationDetail>(`/v1/conversations/${encodeURIComponent(id)}`, { signal });
}

export async function deleteConversation(id: string): Promise<void> {
  await apiFetch(`/v1/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A segment number the thread can hold: a whole number from 0 to MAX_SEGMENTS - 1. */
function isSegment(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value < MAX_SEGMENTS;
}

function usageOf(value: unknown): Usage | null {
  if (!isRecord(value)) return null;
  const { input_tokens, output_tokens } = value;
  if (typeof input_tokens !== "number" || typeof output_tokens !== "number") return null;
  return { input_tokens, output_tokens };
}

/**
 * Turn one server-sent event into a typed event. Unknown event names are ignored, and so is
 * an event whose data does not have the expected shape: the page must not break on it.
 */
export function toAskEvent(message: SseMessage): AskEvent | null {
  let data: unknown;
  try {
    data = JSON.parse(message.data);
  } catch {
    return null;
  }
  if (!isRecord(data)) return null;
  switch (message.event) {
    case "conversation":
      return {
        type: "conversation",
        conversationId: typeof data.conversation_id === "string" ? data.conversation_id : null,
        searchQuery: typeof data.search_query === "string" ? data.search_query : "",
      };
    case "sources":
      if (!Array.isArray(data.sources)) return null;
      return { type: "sources", sources: data.sources as Source[] };
    case "delta":
      if (!isSegment(data.segment) || typeof data.text !== "string") return null;
      return { type: "delta", segment: data.segment, text: data.text };
    case "citation": {
      const { segment, ...citation } = data;
      if (!isSegment(segment)) return null;
      // The page looks the source up by its number and shows the quote.
      if (typeof citation.source !== "number" || !Number.isInteger(citation.source) || citation.source < 0) {
        return null;
      }
      if (typeof citation.cited_text !== "string") return null;
      return { type: "citation", segment, citation: citation as unknown as Citation };
    }
    case "refusal":
      if (typeof data.text !== "string") return null;
      return { type: "refusal", text: data.text };
    case "done":
      return {
        type: "done",
        grounded: data.grounded === true,
        model: typeof data.model === "string" ? data.model : null,
        usage: usageOf(data.usage),
      };
    case "error":
      return { type: "error", detail: typeof data.detail === "string" ? data.detail : "The answer failed." };
    default:
      return null;
  }
}

/**
 * Ask a question and yield the answer as it is written. Abort `signal` to stop.
 * With a conversation id the question is a follow-up: the API rewrites it into a standalone
 * question before it searches.
 */
export async function* askStream(
  question: string,
  conversationId: string | null,
  signal: AbortSignal,
): AsyncGenerator<AskEvent> {
  const response = await apiFetch("/v1/ask", {
    ...jsonBody({ question, conversation_id: conversationId }),
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    signal,
  });
  if (!response.body) throw new ApiError(0, "The answer could not be read.");
  for await (const message of parseSse(response.body)) {
    const event = toAskEvent(message);
    if (event) yield event;
  }
}

// ---- Analytics --------------------------------------------------------------------------

export function getAnalyticsSchema(): Promise<SchemaTable[]> {
  return apiJson<SchemaTable[]>("/v1/analytics/schema");
}

export function queryAnalytics(question: string): Promise<AnalyticsResult> {
  return apiJson<AnalyticsResult>("/v1/analytics/query", jsonBody({ question }));
}

// ---- Agents -----------------------------------------------------------------------------

export function listAgentTools(): Promise<AgentTool[]> {
  return apiJson<AgentTool[]>("/v1/agents/tools");
}

export function startRun(goal: string): Promise<RunDetail> {
  return apiJson<RunDetail>("/v1/agents/runs", jsonBody({ goal }));
}

export function listRuns(): Promise<RunSummary[]> {
  return apiJson<RunSummary[]>("/v1/agents/runs?limit=30");
}

export function getRun(id: string): Promise<RunDetail> {
  return apiJson<RunDetail>(`/v1/agents/runs/${encodeURIComponent(id)}`);
}

export function listApprovals(): Promise<AgentAction[]> {
  return apiJson<AgentAction[]>("/v1/agents/approvals");
}

export function decideAction(
  runId: string,
  actionId: number,
  approve: boolean,
  note: string,
): Promise<RunDetail> {
  return apiJson<RunDetail>(
    `/v1/agents/runs/${encodeURIComponent(runId)}/actions/${actionId}/decision`,
    jsonBody({ approve, note: note.trim() || null }),
  );
}

/** Continue a run whose approved action never finished sending (the API stopped mid-send). */
export function resumeRun(runId: string): Promise<RunDetail> {
  return apiJson<RunDetail>(`/v1/agents/runs/${encodeURIComponent(runId)}/resume`, { method: "POST" });
}

// ---- Usage ------------------------------------------------------------------------------

export function getUsage(days: number): Promise<UsageReport> {
  return apiJson<UsageReport>(`/v1/usage?days=${days}`);
}
