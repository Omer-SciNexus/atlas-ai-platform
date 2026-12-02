/** What the agents page shows about runs and actions, kept apart from the markup so it can be tested. */
import type { ActionStatus, AgentAction, DlpFindings, RunStatus } from "@/lib/api/types";

export type Tone = "neutral" | "ok" | "warn" | "danger";

const TOOL_LABELS: Record<string, string> = {
  search_documents: "Search documents",
  query_analytics: "Query the data",
  send_slack_message: "Send a Slack message",
  create_crm_note: "Add a CRM note",
};

/** A readable name for a tool. A tool this page does not know is shown by its name. */
export function toolLabel(name: string): string {
  return TOOL_LABELS[name] ?? name.replace(/_/g, " ");
}

export const RUN_STATUS: Record<RunStatus, { label: string; tone: Tone }> = {
  running: { label: "Working", tone: "neutral" },
  awaiting_approval: { label: "Needs approval", tone: "warn" },
  completed: { label: "Done", tone: "ok" },
  failed: { label: "Failed", tone: "danger" },
};

export const ACTION_STATUS: Record<ActionStatus, { label: string; tone: Tone }> = {
  executed: { label: "Done", tone: "ok" },
  failed: { label: "Failed", tone: "danger" },
  pending_approval: { label: "Waiting for approval", tone: "warn" },
  approved: { label: "Approved and sent", tone: "ok" },
  rejected: { label: "Rejected", tone: "neutral" },
  blocked: { label: "Blocked", tone: "danger" },
};

/** How often to reload a run: often while it works, now and then while it waits for a person. */
export function pollInterval(status: RunStatus | undefined): number | false {
  if (status === "running") return 2000;
  if (status === "awaiting_approval") return 15_000;
  return false;
}

const DLP_NAMES: Record<keyof DlpFindings, [one: string, many: string]> = {
  email: ["e-mail address", "e-mail addresses"],
  phone: ["phone number", "phone numbers"],
  credit_card: ["card number", "card numbers"],
  us_ssn: ["social security number", "social security numbers"],
  iban: ["bank account number (IBAN)", "bank account numbers (IBAN)"],
  us_routing: ["bank routing number (ABA)", "bank routing numbers (ABA)"],
};

/** "Contains 1 e-mail address", one line per kind of personal data found in the outgoing text. */
export function dlpWarnings(dlp: DlpFindings): string[] {
  return (Object.keys(DLP_NAMES) as Array<keyof DlpFindings>)
    .filter((kind) => (dlp[kind] ?? 0) > 0)
    .map((kind) => {
      const count = dlp[kind]!;
      const [one, many] = DLP_NAMES[kind];
      return `Contains ${count} ${count === 1 ? one : many}`;
    });
}

/**
 * Why the user cannot decide an action, or null when they can. The API decides again; this
 * only explains the disabled buttons. The person who started a run may not approve its
 * actions (the API's default "second person" rule).
 */
export function decisionBlocker(options: {
  canApprove: boolean;
  subject: string | null;
  ownerSub: string;
}): string | null {
  if (!options.canApprove) return "Only admins and owners can approve actions. Ask one of them to review this.";
  if (options.subject !== null && options.subject === options.ownerSub) {
    return "You started this run, so someone else must approve its actions.";
  }
  return null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : value === undefined || value === null ? "" : JSON.stringify(value);
}

export type Outgoing =
  | { kind: "slack"; channel: string; text: string }
  | { kind: "crm"; company: string; note: string };

/** Exactly what a write action sends, or null for a tool this page does not know. */
export function outgoing(action: Pick<AgentAction, "tool" | "arguments">): Outgoing | null {
  const args = action.arguments;
  if (action.tool === "send_slack_message") {
    return { kind: "slack", channel: `#${text(args.channel).replace(/^#/, "")}`, text: text(args.text) };
  }
  if (action.tool === "create_crm_note") {
    return { kind: "crm", company: text(args.company), note: text(args.note) };
  }
  return null;
}

/** The arguments in one short line: `query: "wire transfers"`. */
export function argumentSummary(args: Record<string, unknown>, maxChars = 140): string {
  const line = Object.entries(args)
    .map(([key, value]) => `${key}: ${typeof value === "string" ? `"${value}"` : JSON.stringify(value)}`)
    .join(", ");
  return line.length > maxChars ? `${line.slice(0, maxChars - 1)}…` : line;
}

export interface FoundPassage {
  source: number;
  document: string;
  heading: string | null;
  page: number | null;
  /** The passage holds text that reads like instructions to the model. */
  suspicious: boolean;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** The passages a document search returned. */
export function foundPassages(result: Record<string, unknown> | null): FoundPassage[] {
  const passages = result?.passages;
  if (!Array.isArray(passages)) return [];
  return passages.flatMap((item, index) => {
    const passage = record(item);
    if (!passage) return [];
    return [
      {
        source: typeof passage.source === "number" ? passage.source : index + 1,
        document: text(passage.document) || "Untitled",
        heading: typeof passage.heading === "string" ? passage.heading : null,
        page: typeof passage.page === "number" ? passage.page : null,
        suspicious: typeof passage.warning === "string",
      },
    ];
  });
}

export interface QueryPreview {
  sql: string | null;
  columns: string[];
  rows: unknown[][];
  /** Rows the agent was not shown. */
  more: number;
}

/** The query and first rows of a data question. Null when the result has none. */
export function queryPreview(result: Record<string, unknown> | null, maxRows = 5): QueryPreview | null {
  if (!result || !Array.isArray(result.columns) || !Array.isArray(result.rows)) return null;
  const rows = (result.rows as unknown[]).filter(Array.isArray) as unknown[][];
  const notShown = typeof result.rows_not_shown === "number" ? result.rows_not_shown : 0;
  return {
    sql: typeof result.sql === "string" ? result.sql : null,
    columns: (result.columns as unknown[]).map(text),
    rows: rows.slice(0, maxRows),
    more: Math.max(0, rows.length - maxRows) + notShown,
  };
}

/** The error a tool reported, if any. */
export function resultError(result: Record<string, unknown> | null): string | null {
  return typeof result?.error === "string" ? result.error : null;
}
