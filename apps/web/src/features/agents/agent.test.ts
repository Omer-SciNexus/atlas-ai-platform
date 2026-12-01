import { describe, expect, it } from "vitest";

import {
  argumentSummary,
  decisionBlocker,
  dlpWarnings,
  foundPassages,
  outgoing,
  pollInterval,
  queryPreview,
  resultError,
  toolLabel,
} from "./agent";

describe("toolLabel", () => {
  it("names known tools and shows others readably", () => {
    expect(toolLabel("send_slack_message")).toBe("Send a Slack message");
    expect(toolLabel("open_ticket")).toBe("open ticket");
  });
});

describe("dlpWarnings", () => {
  it("writes one line per kind, singular or plural", () => {
    expect(dlpWarnings({ email: 1, phone: 2, iban: 0 })).toEqual([
      "Contains 1 e-mail address",
      "Contains 2 phone numbers",
    ]);
    expect(dlpWarnings({})).toEqual([]);
  });
});

describe("decisionBlocker", () => {
  it("needs the approve permission", () => {
    expect(decisionBlocker({ canApprove: false, subject: "a", ownerSub: "b" })).toMatch(/Only admins/);
  });

  it("stops the person who started the run", () => {
    expect(decisionBlocker({ canApprove: true, subject: "a", ownerSub: "a" })).toMatch(/someone else/);
  });

  it("lets another approver decide", () => {
    expect(decisionBlocker({ canApprove: true, subject: "a", ownerSub: "b" })).toBeNull();
  });
});

describe("outgoing", () => {
  it("shows the Slack channel with one # and the text", () => {
    expect(
      outgoing({ tool: "send_slack_message", arguments: { channel: "#risk-ops", text: "12 flagged" } }),
    ).toEqual({ kind: "slack", channel: "#risk-ops", text: "12 flagged" });
    expect(outgoing({ tool: "send_slack_message", arguments: { channel: "risk-ops", text: "" } })).toMatchObject({
      channel: "#risk-ops",
    });
  });

  it("shows the CRM company and note, and nothing for other tools", () => {
    expect(
      outgoing({ tool: "create_crm_note", arguments: { company: "Harbor Logistics", note: "Q3 up 8%" } }),
    ).toEqual({ kind: "crm", company: "Harbor Logistics", note: "Q3 up 8%" });
    expect(outgoing({ tool: "search_documents", arguments: { query: "x" } })).toBeNull();
  });
});

describe("argumentSummary", () => {
  it("puts the arguments on one short line", () => {
    expect(argumentSummary({ query: "wire transfers", top_k: 5 })).toBe('query: "wire transfers", top_k: 5');
    expect(argumentSummary({ text: "x".repeat(300) }, 20)).toHaveLength(20);
  });
});

describe("tool results", () => {
  it("lists the passages a search found", () => {
    const passages = foundPassages({
      query: "wire",
      passages: [
        { source: 1, document: "Wire policy", heading: "Approvals", page: 3, text: "..." },
        { source: 2, document: "Memo", heading: null, page: null, text: "...", warning: "reads like instructions" },
        "broken",
      ],
    });
    expect(passages).toEqual([
      { source: 1, document: "Wire policy", heading: "Approvals", page: 3, suspicious: false },
      { source: 2, document: "Memo", heading: null, page: null, suspicious: true },
    ]);
    expect(foundPassages(null)).toEqual([]);
  });

  it("previews the first rows of a data question", () => {
    const preview = queryPreview(
      {
        sql: "SELECT 1",
        columns: ["month", "flagged"],
        rows: [
          ["2026-10", 4],
          ["2026-11", 7],
        ],
        rows_not_shown: 3,
      },
      1,
    );
    expect(preview).toEqual({ sql: "SELECT 1", columns: ["month", "flagged"], rows: [["2026-10", 4]], more: 4 });
    expect(queryPreview({ question: "q", error: "no query" })).toBeNull();
  });

  it("reads a tool's error", () => {
    expect(resultError({ error: "Blocked by data-loss prevention" })).toBe("Blocked by data-loss prevention");
    expect(resultError({ delivered: true })).toBeNull();
  });
});

describe("pollInterval", () => {
  it("polls a working run often and a finished one never", () => {
    expect(pollInterval("running")).toBe(2000);
    expect(pollInterval("awaiting_approval")).toBeGreaterThan(2000);
    expect(pollInterval("completed")).toBe(false);
    expect(pollInterval(undefined)).toBe(false);
  });
});
