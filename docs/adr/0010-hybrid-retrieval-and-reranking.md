# 0010. Hybrid retrieval: vector and keyword search fused by rank, then an optional reranker

Status: accepted (2026-11-24), amended by [0018](0018-hardening-after-review.md).

## Context

Phase 1 found passages by embedding similarity only. Embeddings are good at meaning ("how
much does the bank pay shareholders" finds the dividend), and weak at exact strings: form
names, ratios and codes ("CET1", "Form 8-K", "SAR"), names and numbers. Bank documents are
full of these, and users type them.

## Decision

- Each chunk gets a `tsvector` column that Postgres computes from the heading (weight A) and
  the text (weight B), with a GIN index. It is a generated column, so it can never be out of
  step with the chunk, and it lives under the same row-level security as everything else.
- A question runs two searches: vector (cosine, HNSW) and keyword (`websearch_to_tsquery`
  with the question's words joined by `or`, ranked by `ts_rank_cd`). Joining with `or` lets
  a passage match without containing every word of the question; the rank rewards passages
  with more of the words, closer together. The input is reduced to word characters first, so
  user input can never be a query syntax error.
- The two rankings are merged with reciprocal rank fusion (`k = 60`). Only ranks are used:
  a cosine similarity and a text rank are on different scales and cannot be added.
- Optionally (`ATLAS_RERANK_PROVIDER=voyage`), the top 30 fused candidates are reordered by a
  cross-encoder (Voyage `rerank-2.5`, free allowance, same key as the embeddings). If the
  reranker fails, the fused order is used and a warning is logged.
- `ATLAS_RETRIEVAL_MODE` (`hybrid` or `vector`) and the `mode` field of `/v1/search` select
  the searches, so the evaluation suite can compare them on the same questions.

## Consequences

- Measured on the evaluation set (docs: `services/api/evals/reports/retrieval-ci.md`), hybrid
  ranks the right document first most often: hit@1 0.87 against 0.71 (vector) and 0.82
  (keyword) with the keyless embedder. It is not better on every metric: keyword search ties
  it on hit@3 and hit@5 and finds the answer text in the top 5 slightly more often (0.97
  against 0.95). The CI build fails if these numbers drop.
- Two queries instead of one: about 30 ms instead of 13 ms on a laptop, still small next to
  the model call. The reranker adds a network call.
- English stemming only. Documents in other languages get exact-word matching from the
  keyword search; the vector search still works.
- A dedicated search engine (OpenSearch, Vespa) would add BM25 tuning and more languages, at
  the cost of a second store to keep in sync and to secure per tenant. Not needed at this
  size; the `VectorStore` interface keeps the door open.
