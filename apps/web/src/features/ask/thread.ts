/**
 * The state of the question-and-answer thread.
 *
 * An answer is a list of segments. A segment is a piece of text with the quotes that
 * support it, so the page can show "text [1]" without parsing markers out of the text.
 *
 * The thread belongs to a conversation that the API stores. The id arrives in the first
 * event of the first answer; follow-up questions send it back, so the API can rewrite them
 * into standalone questions before it searches.
 */
import {
  type AskEvent,
  type Citation,
  MAX_SEGMENTS,
  type Source,
  type StoredMessage,
  type Usage,
} from "@/lib/api/types";

export type TurnPhase =
  | "retrieving" // waiting for the passages
  | "answering" // the model is writing
  | "done"
  | "stopped" // the user stopped it
  | "failed";

export interface Segment {
  text: string;
  citations: Citation[];
}

export interface Turn {
  id: string;
  question: string;
  /** The question retrieval used. A follow-up is rewritten, so it can differ from `question`. */
  searchQuery: string | null;
  phase: TurnPhase;
  sources: Source[];
  segments: Segment[];
  /** True when at least one statement cites a source. Null until the answer is finished. */
  grounded: boolean | null;
  refused: boolean;
  model: string | null;
  usage: Usage | null;
  error: string | null;
  /** HTTP status when the request itself failed (503: answers are not configured). */
  errorStatus: number | null;
}

export interface ThreadState {
  /** The stored conversation, or null before the first answer has started. */
  conversationId: string | null;
  turns: Turn[];
}

export const EMPTY_THREAD: ThreadState = { conversationId: null, turns: [] };

export type ThreadAction =
  | { type: "asked"; id: string; question: string }
  | { type: "event"; id: string; event: AskEvent }
  | { type: "closed"; id: string }
  | { type: "stopped"; id: string }
  | { type: "failed"; id: string; message: string; status: number | null }
  | { type: "loaded"; conversationId: string; messages: StoredMessage[] }
  | { type: "cleared" };

export function isActive(turn: Turn): boolean {
  return turn.phase === "retrieving" || turn.phase === "answering";
}

function newTurn(id: string, question: string): Turn {
  return {
    id,
    question,
    searchQuery: null,
    phase: "retrieving",
    sources: [],
    segments: [],
    grounded: null,
    refused: false,
    model: null,
    usage: null,
    error: null,
    errorStatus: null,
  };
}

function withSegment(segments: Segment[], index: number, change: (s: Segment) => Segment): Segment[] {
  // The stream is checked when it is read; this keeps a bad number from filling the answer
  // with thousands of empty segments if one gets through anyway.
  if (!Number.isInteger(index) || index < 0 || index >= MAX_SEGMENTS) return segments;
  const next = segments.slice();
  // Segment numbers normally arrive in order; fill any gap so the index is valid.
  while (next.length <= index) next.push({ text: "", citations: [] });
  next[index] = change(next[index]!);
  return next;
}

function applyEvent(turn: Turn, event: AskEvent): Turn {
  switch (event.type) {
    case "conversation":
      return { ...turn, searchQuery: event.searchQuery || null };
    case "sources":
      return { ...turn, phase: "answering", sources: event.sources };
    case "delta":
      return {
        ...turn,
        segments: withSegment(turn.segments, event.segment, (s) => ({
          ...s,
          text: s.text + event.text,
        })),
      };
    case "citation":
      // A quote can only be shown next to a passage we were given.
      if (!turn.sources[event.citation.source]) return turn;
      return {
        ...turn,
        segments: withSegment(turn.segments, event.segment, (s) => ({
          ...s,
          citations: [...s.citations, event.citation],
        })),
      };
    case "refusal":
      // Text written before a refusal is partial; replace it.
      return { ...turn, refused: true, segments: [{ text: event.text, citations: [] }] };
    case "done":
      return {
        ...turn,
        phase: "done",
        grounded: event.grounded,
        model: event.model,
        usage: event.usage,
      };
    case "error":
      return { ...turn, phase: "failed", error: event.detail };
  }
}

function updateTurn(turns: Turn[], id: string, change: (turn: Turn) => Turn): Turn[] {
  return turns.map((turn) => (turn.id === id ? change(turn) : turn));
}

export function threadReducer(state: ThreadState, action: ThreadAction): ThreadState {
  switch (action.type) {
    case "cleared":
      return EMPTY_THREAD;
    case "loaded":
      return { conversationId: action.conversationId, turns: turnsFromMessages(action.messages) };
    case "asked":
      return { ...state, turns: [...state.turns, newTurn(action.id, action.question)] };
    case "event": {
      const turn = state.turns.find((t) => t.id === action.id);
      // Nothing may change a turn after it has ended (or after the thread was replaced).
      if (!turn || !isActive(turn)) return state;
      const { event } = action;
      // The first answer of a new conversation tells us its id; keep it for the follow-ups.
      const conversationId =
        event.type === "conversation" && event.conversationId && !state.conversationId
          ? event.conversationId
          : state.conversationId;
      return { conversationId, turns: updateTurn(state.turns, action.id, (t) => applyEvent(t, event)) };
    }
    case "closed":
      // The stream ended without a "done" event.
      return {
        ...state,
        turns: updateTurn(state.turns, action.id, (turn) =>
          isActive(turn) ? { ...turn, phase: "failed", error: "The answer was cut off. Ask again." } : turn,
        ),
      };
    case "stopped":
      return {
        ...state,
        turns: updateTurn(state.turns, action.id, (turn) =>
          isActive(turn) ? { ...turn, phase: "stopped" } : turn,
        ),
      };
    case "failed":
      return {
        ...state,
        turns: updateTurn(state.turns, action.id, (turn) =>
          isActive(turn)
            ? { ...turn, phase: "failed", error: action.message, errorStatus: action.status }
            : turn,
        ),
      };
  }
}

/**
 * Rebuild the turns of a stored conversation. Each question is followed by its answer; a
 * question without an answer (it failed, or was stopped) is shown as failed.
 */
export function turnsFromMessages(messages: readonly StoredMessage[]): Turn[] {
  const turns: Turn[] = [];
  for (const message of messages) {
    if (message.role === "user") {
      turns.push({
        ...newTurn(`message-${message.id}`, message.content),
        searchQuery: message.search_query,
        phase: "failed",
        error: "No answer was saved for this question.",
      });
      continue;
    }
    const turn = turns.at(-1);
    // An answer belongs to the question before it; one without a question is skipped.
    if (!turn || turn.phase === "done") continue;
    const sources = message.sources;
    turns[turns.length - 1] = {
      ...turn,
      phase: "done",
      error: null,
      sources,
      segments: message.segments.map((segment) => ({
        text: segment.text,
        citations: segment.citations.filter((c) => sources[c.source] !== undefined),
      })),
      grounded: message.grounded,
      model: message.model,
    };
  }
  return turns;
}

function normalize(text: string): string {
  return text.trim().replace(/\s+/g, " ").toLowerCase();
}

/** The rewritten question, when retrieval searched for something other than what was asked. */
export function rewrittenQuery(turn: Turn): string | null {
  if (!turn.searchQuery) return null;
  return normalize(turn.searchQuery) === normalize(turn.question) ? null : turn.searchQuery;
}

/** The distinct sources a segment cites, in the order they were cited. */
export function citedSources(segment: Segment): number[] {
  return [...new Set(segment.citations.map((c) => c.source))];
}

/** Every quote the answer takes from one source. */
export function quotesFrom(turn: Turn, source: number): string[] {
  const quotes = turn.segments.flatMap((s) =>
    s.citations.filter((c) => c.source === source).map((c) => c.cited_text),
  );
  return [...new Set(quotes)];
}
