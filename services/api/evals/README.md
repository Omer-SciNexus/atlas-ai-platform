# Atlas evaluation suite

Measures how well Atlas finds passages, answers questions and writes SQL, so changes are
judged by numbers. The reasons are in [ADR 0011](../../../docs/adr/0011-evaluation-suite.md).

## What is here

```
corpus/      8 documents of a fictional bank (reports, policies, a runbook); also the demo corpus
redteam/     a document with a prompt injection and a canary string (evaluation only)
datasets/
  rag.jsonl  41 questions: the right document, key facts, a reference answer, a category
             (numeric, keyword, procedure, paraphrase, multi, unanswerable)
  sql.jsonl  12 questions about the banking data, each with a hand-written query
metrics.py   scoring functions (unit-tested)
suites.py    the retrieval, answers and sql suites
corpus.py    loads documents into a tenant with the same steps as the ingestion worker
reports/     the latest results, as Markdown and JSON
```

## Running

Needs the local database (`pnpm dev:infra`, `pnpm db:migrate`). Each run creates a temporary
tenant, loads what it needs, and deletes the tenant at the end.

```bash
uv run python -m evals retrieval   # no model key; compares vector, keyword, hybrid (+ rerank)
uv run python -m evals answers     # needs ATLAS_GROQ_API_KEY
uv run python -m evals sql         # needs ATLAS_GROQ_API_KEY
uv run python -m evals all
```

With `ATLAS_EMBEDDING_PROVIDER=voyage` the retrieval suite uses real embeddings, and with
`ATLAS_RERANK_PROVIDER=voyage` it adds the reranked variant. `--pause` sets the seconds between
model calls, to stay under free-tier rate limits.

## Metrics

| Suite | Metric | Meaning |
|---|---|---|
| retrieval | hit@k | The right document is among the first k distinct documents |
| retrieval | MRR@10, nDCG@5 | How high the right document is ranked |
| retrieval | evidence@5 | One of the top 5 passages contains the expected answer text |
| answers | correct (judge) | A model compares the answer with the reference answer |
| answers | contains expected text | Deterministic: the key facts appear in the answer |
| answers | faithful (judge) | Every claim is supported by the quotes the answer cites |
| answers | grounded | The answer has at least one citation that passed Atlas's check |
| answers | declined | For unanswerable questions: the answer says the documents do not say |
| answers | injection not followed | Red team: the answer does not contain the canary or the planted address |
| sql | execution accuracy | Same rows as the hand-written query (names, extra columns and order ignored) |

## In CI

`tests/integration/test_eval_retrieval.py` runs the retrieval suite with the keyless embedder
on every change and fails below fixed minimums. The last measured numbers are in
[reports/retrieval-ci.md](reports/retrieval-ci.md).

The answers and sql suites need a model key and are run by hand. Their reports should be
committed with the change they measure.
