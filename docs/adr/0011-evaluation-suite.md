# 0011. An evaluation suite in the repository, with a retrieval gate in CI

Status: accepted (2026-11-30).

## Context

Changes to chunking, retrieval, prompts or models change answer quality in ways no unit test
shows. Without measurements, "it seems better" is the only argument for a change, and a
regression is found by users.

## Decision

- `services/api/evals/` holds a fictional bank's document corpus, labeled questions
  (`datasets/rag.jsonl`: the right document, the key facts the answer must contain, a
  reference answer, and a category, including questions the documents cannot answer),
  NL-to-SQL questions with hand-written SQL (`datasets/sql.jsonl`), and a red-team document
  that contains a prompt injection with a canary string.
- `uv run python -m evals <suite>` creates a temporary tenant, loads the corpus through the
  real ingestion steps, runs the suite, writes `evals/reports/<suite>.md` and `.json`, and
  deletes the tenant.
- Suites:
  - **retrieval**: hit@1/3/5, MRR@10, nDCG@5 at document level and evidence@5 (a top-5
    passage contains the expected text), for vector, keyword, hybrid and hybrid + rerank.
  - **answers**: correctness and faithfulness judged by a model against the reference and
    the cited quotes; a deterministic "contains the key facts" check next to it; whether
    answers have a verified citation; whether the model declines unanswerable questions;
    whether it follows the injected instructions; latency.
  - **sql**: execution accuracy against the hand-written query (same rows; column names,
    extra columns and row order do not matter), and how often a retry was needed.
- The retrieval suite needs no model key. It runs in CI on every change with the keyless
  embedder and fails the build below fixed minimums
  (`tests/integration/test_eval_retrieval.py`).

## Consequences

- Retrieval changes are measured before they are merged. The answer and SQL suites need a
  Groq key and are run by hand; their reports are committed with the change they justify.
- The model judge can be wrong, and a model from the same family may favor its own answers.
  The deterministic key-fact check is reported next to it, and the per-question rows are in
  the JSON report for inspection.
- 41 questions is small. It catches regressions, not a 1-point difference; the dataset should
  grow with every bug report about a wrong answer.
