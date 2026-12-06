import { describe, expect, it } from "vitest";

import { fileExtension, MAX_UPLOAD_BYTES, rejectionReason } from "@/features/documents/files";
import { formatTimings, parseMode, scoreMeaning } from "@/features/search/modes";
import { errorFromResponse, parseRetryAfter, retryHint, withRetryHint } from "@/lib/api/client";
import { toAskEvent } from "@/lib/api/endpoints";
import { safeReturnTo } from "@/lib/auth/return-to";
import {
  formatBytes,
  formatCompact,
  formatMoney,
  formatMs,
  formatPercent,
  formatRelativeTime,
  formatScore,
} from "@/lib/format";

describe("safeReturnTo", () => {
  it("accepts a path inside the app", () => {
    expect(safeReturnTo("/documents")).toBe("/documents");
    expect(safeReturnTo("/search?q=income")).toBe("/search?q=income");
  });

  it.each([
    ["another site", "https://evil.example/ask"],
    ["a protocol-relative address", "//evil.example"],
    ["a backslash trick", "/\\evil.example"],
    ["the sign-in callback", "/auth/callback?code=1"],
    ["a missing value", undefined],
    ["a non-string", 42],
  ])("falls back to /ask for %s", (_name, value) => {
    expect(safeReturnTo(value)).toBe("/ask");
  });
});

describe("errorFromResponse", () => {
  it("reads the detail and request id of a problem+json body", async () => {
    const response = new Response(
      JSON.stringify({ status: 415, detail: "Unsupported file type", request_id: "req-1" }),
      { status: 415, headers: { "Content-Type": "application/problem+json" } },
    );
    const error = await errorFromResponse(response);
    expect(error).toMatchObject({ status: 415, message: "Unsupported file type", requestId: "req-1" });
  });

  it("falls back to a message for the status when the body is not JSON", async () => {
    const response = new Response("<html>Bad gateway</html>", {
      status: 502,
      headers: { "X-Request-ID": "req-2" },
    });
    const error = await errorFromResponse(response);
    expect(error.message).toBe("The server had a problem. Try again.");
    expect(error.requestId).toBe("req-2");
  });
});

describe("Retry-After", () => {
  it("reads seconds or an HTTP date", () => {
    expect(parseRetryAfter("42")).toBe(42);
    const now = Date.parse("2026-11-30T12:00:00Z");
    expect(parseRetryAfter("Mon, 30 Nov 2026 12:01:30 GMT", now)).toBe(90);
    expect(parseRetryAfter("soon")).toBeNull();
    expect(parseRetryAfter(null)).toBeNull();
  });

  it("says how long to wait in a unit that fits", () => {
    expect(retryHint(1)).toBe("Try again in 1 second.");
    expect(retryHint(42)).toBe("Try again in 42 seconds.");
    expect(retryHint(600)).toBe("Try again in 10 minutes.");
    expect(retryHint(5 * 3600)).toBe("Try again in 5 hours.");
  });

  it("replaces a vague try-again sentence with the wait", () => {
    expect(withRetryHint("Too many requests. Wait a moment and try again.", 42)).toBe(
      "Too many requests. Try again in 42 seconds.",
    );
    expect(withRetryHint("Your organization has used its AI budget for today.", 7200)).toBe(
      "Your organization has used its AI budget for today. Try again in 2 hours.",
    );
  });

  it("adds the wait to a 429 error", async () => {
    const response = new Response(JSON.stringify({ detail: "Too many requests. Wait a moment and try again." }), {
      status: 429,
      headers: { "Retry-After": "17" },
    });
    const error = await errorFromResponse(response);
    expect(error).toMatchObject({ status: 429, retryAfter: 17, message: "Too many requests. Try again in 17 seconds." });
  });

  it("leaves other errors as the server wrote them", async () => {
    const response = new Response(JSON.stringify({ detail: "AI features are not configured on this server." }), {
      status: 503,
      headers: { "Retry-After": "10" },
    });
    expect((await errorFromResponse(response)).message).toBe("AI features are not configured on this server.");
  });
});

describe("toAskEvent", () => {
  it("reads the conversation event", () => {
    const event = toAskEvent({
      event: "conversation",
      data: JSON.stringify({ conversation_id: "c1", search_query: "How did costs change?" }),
    });
    expect(event).toEqual({ type: "conversation", conversationId: "c1", searchQuery: "How did costs change?" });
    expect(toAskEvent({ event: "conversation", data: JSON.stringify({ conversation_id: null, search_query: "q" }) })).toEqual({
      type: "conversation",
      conversationId: null,
      searchQuery: "q",
    });
  });

  it("separates the segment from the citation", () => {
    const event = toAskEvent({
      event: "citation",
      data: JSON.stringify({ segment: 2, source: 0, cited_text: "Revenue rose." }),
    });
    expect(event).toEqual({
      type: "citation",
      segment: 2,
      citation: { source: 0, cited_text: "Revenue rose." },
    });
  });

  it("reads a done event without a model call", () => {
    const event = toAskEvent({
      event: "done",
      data: JSON.stringify({ grounded: false, model: null, usage: null }),
    });
    expect(event).toEqual({ type: "done", grounded: false, model: null, usage: null });
  });

  it("ignores unknown events and broken data", () => {
    expect(toAskEvent({ event: "ping", data: "{}" })).toBeNull();
    expect(toAskEvent({ event: "delta", data: "{not json" })).toBeNull();
  });

  it("reads a delta with a valid segment number", () => {
    expect(toAskEvent({ event: "delta", data: JSON.stringify({ segment: 999, text: "Hi" }) })).toEqual({
      type: "delta",
      segment: 999,
      text: "Hi",
    });
  });

  it.each([
    ["a negative segment", { segment: -1, text: "x" }],
    ["a fractional segment", { segment: 1.5, text: "x" }],
    ["a segment that is too large", { segment: 1000, text: "x" }],
    ["a segment given as text", { segment: "0", text: "x" }],
    ["text that is not a string", { segment: 0, text: 42 }],
    ["missing text", { segment: 0 }],
  ])("drops a delta with %s", (_, data) => {
    expect(toAskEvent({ event: "delta", data: JSON.stringify(data) })).toBeNull();
  });

  it("drops a citation with a bad segment or source", () => {
    const citation = (data: object) => toAskEvent({ event: "citation", data: JSON.stringify(data) });
    expect(citation({ segment: 1e9, source: 0, cited_text: "q" })).toBeNull();
    expect(citation({ segment: 0, source: -1, cited_text: "q" })).toBeNull();
    expect(citation({ segment: 0, source: 0 })).toBeNull();
  });

  it("drops sources that are not a list and a refusal without text", () => {
    expect(toAskEvent({ event: "sources", data: JSON.stringify({ sources: "none" }) })).toBeNull();
    expect(toAskEvent({ event: "sources", data: JSON.stringify({ sources: [] }) })).toEqual({
      type: "sources",
      sources: [],
    });
    expect(toAskEvent({ event: "refusal", data: JSON.stringify({ text: null }) })).toBeNull();
  });

  it("drops data that is not an object", () => {
    expect(toAskEvent({ event: "delta", data: "null" })).toBeNull();
    expect(toAskEvent({ event: "sources", data: "[1, 2]" })).toBeNull();
  });

  it("reads usage only when both counts are numbers", () => {
    const done = (usage: unknown) =>
      toAskEvent({ event: "done", data: JSON.stringify({ grounded: true, model: "m", usage }) });
    expect(done({ input_tokens: 3, output_tokens: 4 })).toMatchObject({
      usage: { input_tokens: 3, output_tokens: 4 },
    });
    expect(done({ input_tokens: "3" })).toMatchObject({ usage: null });
  });
});

describe("rejectionReason", () => {
  it("accepts the supported types in any letter case", () => {
    expect(rejectionReason({ name: "Report.PDF", size: 10 })).toBeNull();
    expect(rejectionReason({ name: "notes.md", size: 10 })).toBeNull();
  });

  it("rejects other types, empty files and files over the limit", () => {
    expect(rejectionReason({ name: "sheet.xlsx", size: 10 })).toMatch(/not supported/);
    expect(rejectionReason({ name: "README", size: 10 })).toMatch(/not supported/);
    expect(rejectionReason({ name: "empty.txt", size: 0 })).toMatch(/empty/);
    expect(rejectionReason({ name: "big.pdf", size: MAX_UPLOAD_BYTES + 1 })).toMatch(/25 MB/);
  });

  it("does not treat a dotfile name as an extension", () => {
    expect(fileExtension(".pdf")).toBe("");
  });
});

describe("format", () => {
  it("formats sizes", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(25 * 1024 * 1024)).toBe("25.0 MB");
  });

  it("formats numbers for tiles, axes and tables", () => {
    expect(formatScore(0.0328)).toBe("0.033");
    expect(formatScore(0.82)).toBe("0.82");
    expect(formatCompact(1_234_567)).toBe("1.2M");
    expect(formatMoney(-1234.5)).toBe("-$1,234.50");
    expect(formatMoney(2_500_000, true)).toBe("$2.5M");
    expect(formatPercent(0.034)).toBe("3.4%");
    expect(formatPercent(0.5)).toBe("50%");
    expect(formatMs(840)).toBe("840 ms");
    expect(formatMs(2400)).toBe("2.4 s");
  });

  it("formats times relative to now", () => {
    const now = new Date("2026-11-28T12:00:00Z");
    expect(formatRelativeTime("2026-11-28T11:59:58Z", now)).toBe("just now");
    expect(formatRelativeTime("2026-11-28T11:57:00Z", now)).toBe("3 minutes ago");
    expect(formatRelativeTime("2026-11-27T12:00:00Z", now)).toBe("yesterday");
  });
});

describe("search modes", () => {
  it("falls back to hybrid for a missing or unknown mode", () => {
    expect(parseMode("keyword")).toBe("keyword");
    expect(parseMode(null)).toBe("hybrid");
    expect(parseMode("magic")).toBe("hybrid");
  });

  it("lists the steps that ran, in pipeline order", () => {
    expect(formatTimings({ rerank_ms: 120.4, embed_ms: 41.2, vector_ms: 12 })).toBe(
      "embed 41 ms · vector 12 ms · rerank 120 ms",
    );
    expect(formatTimings({})).toBe("");
  });

  it("explains the score by how it was made", () => {
    expect(scoreMeaning("vector", false)).toMatch(/Cosine/);
    expect(scoreMeaning("hybrid", true)).toMatch(/Reranker/);
  });
});
