/** Shapes of the Atlas API (services/api). Keep in step with the routers there. */

export type Role = "viewer" | "editor" | "admin" | "owner";

export type Permission =
  | "documents:read"
  | "documents:write"
  | "agents:run"
  | "agents:approve"
  | "analytics:query"
  | "users:manage"
  | "audit:read"
  | "tenant:manage";

export interface Me {
  user_id: string;
  email: string | null;
  display_name: string | null;
  role: Role;
  permissions: Permission[];
  tenant: { id: string; slug: string; name: string };
}

export type DocumentStatus = "pending" | "processing" | "ready" | "failed";

export interface AtlasDocument {
  id: string;
  title: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  status: DocumentStatus;
  error: string | null;
  chunk_count: number;
  created_at: string;
  updated_at: string;
}

export interface DocumentPage {
  items: AtlasDocument[];
  next_cursor: string | null;
}

/** One retrieved passage. */
export interface Source {
  index: number;
  chunk_id: string;
  document_id: string;
  document_title: string;
  heading: string | null;
  page: number | null;
  score: number;
  content: string;
}

/** A quote from a source that supports one segment of an answer. */
export interface Citation {
  source: number;
  document_id: string;
  document_title: string;
  page: number | null;
  cited_text: string;
  start_char: number;
  end_char: number;
}

export interface Usage {
  input_tokens: number;
  output_tokens: number;
}

/**
 * Segment numbers of an answer run from 0 up to, but not including, this. A larger number
 * would make the page build thousands of empty segments, so the event is dropped.
 */
export const MAX_SEGMENTS = 1000;

/** The events of the `/v1/ask` stream. */
export type AskEvent =
  /** First event: the conversation (null when not saved) and the question used for retrieval. */
  | { type: "conversation"; conversationId: string | null; searchQuery: string }
  | { type: "sources"; sources: Source[] }
  | { type: "delta"; segment: number; text: string }
  | { type: "citation"; segment: number; citation: Citation }
  | { type: "refusal"; text: string }
  | { type: "done"; grounded: boolean; model: string | null; usage: Usage | null }
  | { type: "error"; detail: string };

export interface AuditEvent {
  id: number;
  actor_user_id: string | null;
  actor_subject: string | null;
  action: string;
  resource_type: string | null;
  resource_id: string | null;
  request_id: string | null;
  details: Record<string, unknown>;
  occurred_at: string;
}

// ---- Conversations ----------------------------------------------------------------------

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

/** A stored citation is nested in its segment, so it has no segment number. */
export interface StoredSegment {
  text: string;
  citations: Citation[];
}

export interface StoredMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  /** For a question: the standalone question retrieval used, when it differs. */
  search_query: string | null;
  segments: StoredSegment[];
  sources: Source[];
  grounded: boolean | null;
  model: string | null;
  created_at: string;
}

export interface ConversationDetail extends Conversation {
  messages: StoredMessage[];
}

// ---- Search -----------------------------------------------------------------------------

export type SearchMode = "hybrid" | "vector" | "keyword";

export interface SearchTimings {
  embed_ms?: number;
  vector_ms?: number;
  keyword_ms?: number;
  rerank_ms?: number;
}

export interface SearchResult {
  results: Source[];
  mode: SearchMode;
  reranked: boolean;
  timings_ms: SearchTimings;
}

// ---- Analytics --------------------------------------------------------------------------

export interface SchemaTable {
  table: string;
  columns: Array<{ name: string; description: string }>;
}

export type Cell = string | number | boolean | null;

export interface ChartSpec {
  type: "bar" | "line";
  x: string;
  y: string;
}

export interface AnalyticsResult {
  question: string;
  /** The query that ran. Null when the data cannot answer the question. */
  sql: string | null;
  explanation: string;
  columns: string[];
  rows: Cell[][];
  row_count: number;
  /** More rows matched than were returned. */
  truncated: boolean;
  chart: ChartSpec | null;
  attempts: number;
  model: string | null;
}

// ---- Agents -----------------------------------------------------------------------------

export type ToolRisk = "read" | "write";

export interface AgentTool {
  name: string;
  description: string;
  risk: ToolRisk;
}

export type RunStatus = "running" | "awaiting_approval" | "completed" | "failed";

export type ActionStatus =
  | "executed"
  | "failed"
  | "pending_approval"
  | "approved"
  | "rejected"
  | "blocked";

/** How many items of each kind of personal data were found in an outgoing text. */
export type DlpFindings = Partial<
  Record<"email" | "phone" | "credit_card" | "us_ssn" | "iban" | "us_routing", number>
>;

export interface AgentAction {
  id: number;
  run_id: string;
  step: number;
  tool: string;
  risk: ToolRisk;
  arguments: Record<string, unknown>;
  status: ActionStatus;
  result: Record<string, unknown> | null;
  dlp: DlpFindings;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
  /** What the approver should know about this kind of action, e.g. that a channel is a label. */
  approver_note: string | null;
  created_at: string;
}

export interface RunSummary {
  id: string;
  owner_sub: string;
  goal: string;
  status: RunStatus;
  steps: number;
  final_answer: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface TranscriptMessage {
  role: "user" | "assistant" | "tool";
  content: string;
  tool_calls?: Array<{ id: string; name: string; arguments: Record<string, unknown> }>;
  tool_call_id?: string;
}

export interface RunDetail extends RunSummary {
  actions: AgentAction[];
  transcript: TranscriptMessage[];
}

// ---- Usage ------------------------------------------------------------------------------

export interface DayUsage {
  /** YYYY-MM-DD (UTC). Days without calls are missing. */
  day: string;
  requests: number;
  errors: number;
  cached: number;
  input_tokens: number;
  output_tokens: number;
}

export interface GroupUsage {
  name: string;
  requests: number;
  tokens: number;
  avg_latency_ms: number;
}

export interface UsageReport {
  /** 0 means no limit. */
  daily_token_budget: number;
  tokens_today: number;
  days: DayUsage[];
  by_model: GroupUsage[];
  by_purpose: GroupUsage[];
  /** Model routes, in the order they are tried: answer, default, fast. */
  models: Record<string, string[]>;
}
