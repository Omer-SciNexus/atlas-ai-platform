# 0009. Free model providers by default, with citations checked by Atlas

Status: accepted (2026-11-30). Amends [0007](0007-citations-from-the-model-api.md).

## Context

Atlas must run and be demonstrated at no cost: no paid API keys and no card on file. The
Claude API is paid, and the citations in 0007 rely on a Claude feature. Free tiers exist for
open-weight models (Groq) and for embeddings (Voyage AI), but those models have no citation
feature: a model that is asked to cite can quote words that are not in the passage.

## Decision

- The default answer provider is Groq (`ATLAS_ANSWER_PROVIDER=groq`), with
  `openai/gpt-oss-120b` (`ATLAS_GROQ_MODEL`). Groq's free tier needs no card. Claude stays
  available with `ATLAS_ANSWER_PROVIDER=anthropic`, and keeps the citations of 0007.
- Passages are sent numbered from 1. The model writes each supporting quote right after the
  statement it supports, as `<cite source="N">exact words</cite>`.
- Atlas checks every quote before it becomes a citation. The quote must be found in passage
  N, allowing only differences in case, spacing, quote marks and dashes; an ellipsis is
  resolved to its longest piece. Quotes shorter than 8 characters are rejected. A quote that
  is not found is dropped and logged; the statement stays, uncited.
- The citation carries the passage's own text and character positions, not the model's
  copy. Clients receive the same `delta` and `citation` events as with Claude, so the web
  app does not change.
- The tags are parsed while the answer streams. Text is held back only while it could be
  the start of a tag, so streaming stays smooth and markup never reaches the user.
- Embeddings default to `voyage-4`, which is covered by Voyage's free allowance (200M
  tokens per account). The size stays 1024 (0006).

## Consequences

- A citation still proves only that the quote exists in the source, as in 0007. Whether the
  statement follows from the quote is measured by the evaluation suite (Phase 2), which can
  now also compare providers.
- An open-weight model follows the citation format less reliably than a trained-in feature.
  Statements whose quotes fail the check appear without a citation, and the answer is marked
  not grounded if none survive. The count of checked and rejected quotes is logged per answer.
- Free tiers have low rate limits. Groq answers with 429 when they are hit, which Atlas turns
  into "The model is busy". Voyage limits embedding throughput until a payment method is
  added, so ingesting large documents is slow; the worker's retries absorb short bursts.
- Free tiers change without notice (Groq retired its Llama models in August 2026). The model
  is a setting, and the provider sits behind the `AnswerGenerator` interface.
