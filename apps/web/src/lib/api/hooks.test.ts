import { describe, expect, it } from "vitest";

import { ingestionProgress, pollDelay } from "./hooks";
import type { AtlasDocument, DocumentStatus } from "./types";

function doc(id: string, status: DocumentStatus): AtlasDocument {
  return {
    id,
    title: id,
    filename: `${id}.pdf`,
    mime_type: "application/pdf",
    size_bytes: 1,
    status,
    error: null,
    chunk_count: 0,
    created_at: "2026-12-01T12:00:00Z",
    updated_at: "2026-12-01T12:00:00Z",
  };
}

describe("ingestionProgress", () => {
  it("lists the documents on their way to ready", () => {
    const pages = [
      { items: [doc("a", "ready"), doc("b", "processing")], next_cursor: "x" },
      { items: [doc("c", "pending"), doc("d", "failed")], next_cursor: null },
    ];
    expect(ingestionProgress(pages)).toBe("b:processing,c:pending");
  });

  it("is empty when nothing is being ingested", () => {
    expect(ingestionProgress(undefined)).toBe("");
    expect(ingestionProgress([{ items: [doc("a", "ready")], next_cursor: null }])).toBe("");
  });
});

describe("pollDelay", () => {
  it("starts at 2 seconds and backs off to 30", () => {
    expect(pollDelay(0, 0)).toBe(2000);
    expect(pollDelay(1, 2000)).toBe(3000);
    expect(pollDelay(2, 5000)).toBe(4500);
    expect(pollDelay(20, 5 * 60_000)).toBe(30_000);
  });

  it("stops after 10 minutes without a change", () => {
    expect(pollDelay(30, 10 * 60_000 - 1)).toBe(30_000);
    expect(pollDelay(30, 10 * 60_000)).toBe(false);
  });
});
