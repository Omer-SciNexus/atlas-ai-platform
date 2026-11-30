# Retrieval evaluation (CI, hash embedder)

Run on 2026-11-30 by `tests/integration/test_eval_retrieval.py`, on Postgres 16 + pgvector.

- 38 answerable questions over 8 documents (`evals/datasets/rag.jsonl`, `evals/corpus/`).
- Embedder: `hash-v1`, the keyless word-matching embedder used in CI. No reranker.
- hit@k: the right document is among the first k distinct documents. evidence@5: one of
  the top 5 passages contains the expected answer text. Latency includes the database
  round trip on a laptop.

| Variant | hit@1 | hit@3 | hit@5 | mrr@10 | ndcg@5 | evidence@5 | p50_ms | p95_ms |
|---|---|---|---|---|---|---|---|---|
| vector | 0.711 | 0.868 | 0.947 | 0.804 | 0.833 | 0.789 | 12.8 | 17.8 |
| keyword | 0.816 | 0.974 | 1 | 0.893 | 0.92 | 0.974 | 11.3 | 14.6 |
| hybrid | 0.868 | 0.974 | 1 | 0.914 | 0.936 | 0.947 | 29.6 | 36.8 |

The hash embedder matches words, not meaning, so the vector numbers here are a floor; with
Voyage embeddings (`ATLAS_EMBEDDING_PROVIDER=voyage`) run `uv run python -m evals retrieval`
for the real comparison, including the reranker. The build fails if these numbers drop
below the minimums in the test.
