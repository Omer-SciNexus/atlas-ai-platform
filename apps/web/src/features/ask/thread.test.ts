import { describe, expect, it } from "vitest";

import type { AskEvent, Citation, Source, StoredMessage } from "@/lib/api/types";

import {
  citedSources,
  EMPTY_THREAD,
  quotesFrom,
  rewrittenQuery,
  threadReducer,
  type ThreadAction,
  type ThreadState,
  type Turn,
  turnsFromMessages,
} from "./thread";

function source(index: number): Source {
  return {
    index,
    chunk_id: `chunk-${index}`,
    document_id: "doc",
    document_title: "Annual report",
    heading: null,
    page: 1,
    score: 0.8,
    content: "Revenue rose 12%. Costs fell 3%.",
  };
}

function citation(sourceIndex: number, text: string): Citation {
  return {
    source: sourceIndex,
    document_id: "doc",
    document_title: "Annual report",
    page: 1,
    cited_text: text,
    start_char: 0,
    end_char: text.length,
  };
}

/** Apply actions to a thread (empty by default). */
function run(actions: ThreadAction[], from: ThreadState = EMPTY_THREAD): ThreadState {
  return actions.reduce(threadReducer, from);
}

function play(events: AskEvent[]): Turn {
  const asked: ThreadAction = { type: "asked", id: "t1", question: "How did revenue change?" };
  const played: ThreadAction[] = events.map((event) => ({ type: "event", id: "t1", event }));
  return run([asked, ...played]).turns[0]!;
}

const DONE: AskEvent = {
  type: "done",
  grounded: true,
  model: "claude",
  usage: { input_tokens: 10, output_tokens: 5 },
};

describe("threadReducer", () => {
  it("starts a turn that is waiting for passages", () => {
    const turn = play([]);
    expect(turn.phase).toBe("retrieving");
    expect(turn.segments).toEqual([]);
  });

  it("builds an answer from sources, text and citations", () => {
    const turn = play([
      { type: "sources", sources: [source(0), source(1)] },
      { type: "delta", segment: 0, text: "Revenue " },
      { type: "delta", segment: 0, text: "rose 12%." },
      { type: "citation", segment: 0, citation: citation(1, "Revenue rose 12%.") },
      { type: "delta", segment: 1, text: " Costs fell." },
      DONE,
    ]);
    expect(turn.phase).toBe("done");
    expect(turn.grounded).toBe(true);
    expect(turn.segments.map((s) => s.text)).toEqual(["Revenue rose 12%.", " Costs fell."]);
    expect(citedSources(turn.segments[0]!)).toEqual([1]);
    expect(turn.usage).toEqual({ input_tokens: 10, output_tokens: 5 });
  });

  it("ignores text for a segment number it cannot hold", () => {
    const turn = play([
      { type: "sources", sources: [source(0)] },
      { type: "delta", segment: 0, text: "Kept." },
      { type: "delta", segment: 1_000_000, text: "Too far." },
      { type: "delta", segment: -1, text: "Negative." },
      { type: "delta", segment: 0.5, text: "Half." },
      { type: "citation", segment: Number.NaN, citation: citation(0, "Kept.") },
    ]);
    expect(turn.segments).toEqual([{ text: "Kept.", citations: [] }]);
  });

  it("moves to answering when the passages arrive", () => {
    expect(play([{ type: "sources", sources: [source(0)] }]).phase).toBe("answering");
  });

  it("ignores a citation for a passage it was not given", () => {
    const turn = play([
      { type: "sources", sources: [source(0)] },
      { type: "delta", segment: 0, text: "Text." },
      { type: "citation", segment: 0, citation: citation(5, "Text.") },
    ]);
    expect(turn.segments[0]!.citations).toEqual([]);
  });

  it("replaces partial text when the model refuses", () => {
    const turn = play([
      { type: "sources", sources: [source(0)] },
      { type: "delta", segment: 0, text: "Partial" },
      { type: "refusal", text: "I can't help with this request." },
      { ...DONE, grounded: false },
    ]);
    expect(turn.refused).toBe(true);
    expect(turn.segments).toEqual([{ text: "I can't help with this request.", citations: [] }]);
  });

  it("keeps the text written before an error in the stream", () => {
    const turn = play([
      { type: "sources", sources: [source(0)] },
      { type: "delta", segment: 0, text: "Revenue" },
      { type: "error", detail: "The model is temporarily unavailable." },
    ]);
    expect(turn.phase).toBe("failed");
    expect(turn.error).toBe("The model is temporarily unavailable.");
    expect(turn.segments[0]!.text).toBe("Revenue");
  });

  it("fails a turn whose stream ends without a done event", () => {
    const { turns } = run([
      { type: "asked", id: "t1", question: "q" },
      { type: "closed", id: "t1" },
    ]);
    expect(turns[0]!.phase).toBe("failed");
  });

  it("leaves a finished turn alone when the stream closes", () => {
    const finished = play([{ type: "sources", sources: [] }, DONE]);
    const { turns } = run([{ type: "closed", id: "t1" }], { conversationId: null, turns: [finished] });
    expect(turns[0]!.phase).toBe("done");
  });

  it("does not change a stopped turn when late events arrive", () => {
    const { turns } = run([
      { type: "asked", id: "t1", question: "q" },
      { type: "stopped", id: "t1" },
      { type: "event", id: "t1", event: { type: "delta", segment: 0, text: "late" } },
    ]);
    expect(turns[0]!.phase).toBe("stopped");
    expect(turns[0]!.segments).toEqual([]);
  });

  it("records the status of a request that failed before streaming", () => {
    const { turns } = run([
      { type: "asked", id: "t1", question: "q" },
      { type: "failed", id: "t1", message: "Not configured", status: 503 },
    ]);
    expect(turns[0]).toMatchObject({ phase: "failed", error: "Not configured", errorStatus: 503 });
  });

  it("only changes the turn the action names", () => {
    const { turns } = run([
      { type: "asked", id: "t1", question: "first" },
      { type: "asked", id: "t2", question: "second" },
      { type: "stopped", id: "t2" },
    ]);
    expect(turns.map((t) => t.phase)).toEqual(["retrieving", "stopped"]);
  });

  it("clears the thread and forgets the conversation", () => {
    const state = { conversationId: "c1", turns: [play([])] };
    expect(threadReducer(state, { type: "cleared" })).toEqual(EMPTY_THREAD);
  });
});

describe("conversations", () => {
  const started: AskEvent = { type: "conversation", conversationId: "c1", searchQuery: "q" };

  it("keeps the conversation id from the first event", () => {
    const state = run([
      { type: "asked", id: "t1", question: "q" },
      { type: "event", id: "t1", event: started },
    ]);
    expect(state.conversationId).toBe("c1");
    expect(state.turns[0]!.phase).toBe("retrieving");
  });

  it("does not take an id from an answer that was stopped", () => {
    const state = run([
      { type: "asked", id: "t1", question: "q" },
      { type: "stopped", id: "t1" },
      { type: "event", id: "t1", event: started },
    ]);
    expect(state.conversationId).toBeNull();
  });

  it("ignores an event for a turn of a thread that was replaced", () => {
    expect(run([{ type: "event", id: "old", event: started }])).toEqual(EMPTY_THREAD);
  });

  it("keeps the first id when a follow-up reports one", () => {
    const state = run(
      [
        { type: "asked", id: "t2", question: "and costs?" },
        {
          type: "event",
          id: "t2",
          event: { type: "conversation", conversationId: "other", searchQuery: "How did costs change?" },
        },
      ],
      { conversationId: "c1", turns: [] },
    );
    expect(state.conversationId).toBe("c1");
    expect(state.turns[0]!.searchQuery).toBe("How did costs change?");
  });
});

describe("rewrittenQuery", () => {
  function turnWith(question: string, searchQuery: string | null): Turn {
    return { ...play([]), question, searchQuery };
  }

  it("shows a follow-up that was rewritten", () => {
    expect(rewrittenQuery(turnWith("and costs?", "How did costs change in 2025?"))).toBe(
      "How did costs change in 2025?",
    );
  });

  it("hides a query that only differs in case or spaces", () => {
    expect(rewrittenQuery(turnWith("How did revenue change?", " how did  revenue change? "))).toBeNull();
    expect(rewrittenQuery(turnWith("q", null))).toBeNull();
  });
});

describe("turnsFromMessages", () => {
  function message(change: Partial<StoredMessage>): StoredMessage {
    return {
      id: 1,
      role: "user",
      content: "",
      search_query: null,
      segments: [],
      sources: [],
      grounded: null,
      model: null,
      created_at: "2026-11-28T12:00:00Z",
      ...change,
    };
  }

  function answer(id: number, text: string, change: Partial<StoredMessage> = {}): StoredMessage {
    return message({ id, role: "assistant", content: text, segments: [{ text, citations: [] }], ...change });
  }

  it("pairs each question with its answer", () => {
    const turns = turnsFromMessages([
      message({ id: 1, content: "How did revenue change?" }),
      answer(2, "Revenue rose 12%.", {
        segments: [{ text: "Revenue rose 12%.", citations: [citation(0, "Revenue rose 12%.")] }],
        sources: [source(0)],
        grounded: true,
        model: "groq:openai/gpt-oss-120b",
      }),
      message({ id: 3, content: "and costs?", search_query: "How did costs change?" }),
      answer(4, "Costs fell.", { grounded: false }),
    ]);
    expect(turns).toHaveLength(2);
    expect(turns[0]).toMatchObject({ id: "message-1", phase: "done", grounded: true, error: null });
    expect(citedSources(turns[0]!.segments[0]!)).toEqual([0]);
    expect(turns[1]).toMatchObject({ question: "and costs?", searchQuery: "How did costs change?" });
  });

  it("shows a question without an answer as failed", () => {
    const turns = turnsFromMessages([
      message({ id: 1, content: "first" }),
      message({ id: 2, content: "second" }),
      answer(3, "Answer"),
    ]);
    expect(turns.map((t) => t.phase)).toEqual(["failed", "done"]);
    expect(turns[0]!.error).toMatch(/No answer/);
  });

  it("drops citations to passages that were not stored", () => {
    const turns = turnsFromMessages([
      message({ id: 1, content: "q" }),
      answer(2, "A.", { segments: [{ text: "A.", citations: [citation(3, "A.")] }], sources: [source(0)] }),
    ]);
    expect(turns[0]!.segments[0]!.citations).toEqual([]);
  });

  it("loads a conversation into the thread", () => {
    const state = threadReducer(EMPTY_THREAD, {
      type: "loaded",
      conversationId: "c9",
      messages: [message({ id: 1, content: "q" })],
    });
    expect(state.conversationId).toBe("c9");
    expect(state.turns).toHaveLength(1);
  });
});

describe("quotesFrom", () => {
  it("lists each quote from a source once", () => {
    const turn = play([
      { type: "sources", sources: [source(0), source(1)] },
      { type: "delta", segment: 0, text: "A." },
      { type: "citation", segment: 0, citation: citation(0, "Revenue rose 12%.") },
      { type: "delta", segment: 1, text: "B." },
      { type: "citation", segment: 1, citation: citation(0, "Revenue rose 12%.") },
      { type: "citation", segment: 1, citation: citation(1, "Costs fell 3%.") },
    ]);
    expect(quotesFrom(turn, 0)).toEqual(["Revenue rose 12%."]);
    expect(quotesFrom(turn, 1)).toEqual(["Costs fell 3%."]);
  });
});
