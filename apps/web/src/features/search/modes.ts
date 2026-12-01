import type { SearchMode, SearchTimings } from "@/lib/api/types";

export const DEFAULT_MODE: SearchMode = "hybrid";

export const MODES: ReadonlyArray<{ value: SearchMode; label: string; explanation: string }> = [
  {
    value: "hybrid",
    label: "Hybrid",
    explanation:
      "Runs both searches below and merges their rankings. A passage both of them rank high comes first.",
  },
  {
    value: "vector",
    label: "Vector",
    explanation:
      "Compares meaning: finds passages that say the same thing, even in other words.",
  },
  {
    value: "keyword",
    label: "Keyword",
    explanation:
      "Matches your words (full-text search). Best for names, codes and exact numbers.",
  },
];

/** The mode from the address. Anything unknown falls back to the default. */
export function parseMode(value: string | null): SearchMode {
  return MODES.some((mode) => mode.value === value) ? (value as SearchMode) : DEFAULT_MODE;
}

/** What the score on a passage means. Each mode scores on its own scale. */
export function scoreMeaning(mode: SearchMode, reranked: boolean): string {
  if (reranked) return "Reranker score: how well the passage answers the query (higher is better)";
  switch (mode) {
    case "vector":
      return "Cosine similarity between the query and the passage (1 is identical)";
    case "keyword":
      return "Full-text rank: how often and how close your words appear (higher is better)";
    case "hybrid":
      return "Fused rank: higher when both searches rank the passage high";
  }
}

const STEP_LABELS: Array<[keyof SearchTimings, string]> = [
  ["embed_ms", "embed"],
  ["vector_ms", "vector"],
  ["keyword_ms", "keyword"],
  ["rerank_ms", "rerank"],
];

/** "embed 41 ms · vector 12 ms", in pipeline order, for the steps that ran. */
export function formatTimings(timings: SearchTimings): string {
  return STEP_LABELS.filter(([key]) => typeof timings[key] === "number")
    .map(([key, label]) => `${label} ${Math.round(timings[key]!)} ms`)
    .join(" · ");
}
