# 0016. Guardrails: injection signals, data-loss prevention on outbound actions, hardened HTTP

Status: accepted (2026-11-26), amended by [0018](0018-hardening-after-review.md).

## Context

Atlas feeds models with text written by many people, and since Phase 4 a model can propose
actions that leave the company. The main risks are indirect prompt injection (instructions
hidden in a document or a result), sensitive data leaving through an agent action or a log,
and the usual web risks for an API that holds tenant data.

## Decision

Defense in layers, none of them trusted alone:

- **Structure first.** System prompts say passages and tool results are data, not
  instructions. Citations are checked against the passages (0009), so an answer cannot invent
  sources. Write actions need a person (0013). Analytics SQL is checked in four layers (0015).
- **Injection signals** (`guardrails/injection.py`): known phrasings aimed at a model
  ("ignore previous instructions", "reveal the system prompt"), chat or citation markup, and
  invisible characters. Patterns target what a model is told, not what employees are told:
  "do not disregard the policies" and "never tell anyone your PIN" are not flagged (tests pin
  this). At ingestion, invisible characters are removed before chunking and a document with
  suspicious passages gets an audit event. At question time a suspicious passage is shown to
  the model with a warning in its title, or left out (`ATLAS_INJECTION_ACTION=drop`).
  Questions and agent goals get a score in the audit log.
- **Data-loss prevention** (`guardrails/pii.py`): e-mail addresses, phone numbers, card
  numbers (Luhn-checked), US social security numbers and IBANs (mod-97 checked). The text of
  an outbound agent action is scanned before approval: cards, SSNs and IBANs block it, the
  rest is shown to the approver.
- **HTTP**: every API response gets `X-Content-Type-Options`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer` and a CSP of `default-src 'none'`; `/v1` responses get
  `Cache-Control: no-store`; HSTS in staging and production. The web app sends a nonce-based
  CSP. Errors never include stack traces (problem+json with a request id).
- **Abuse**: per-user rate limits and per-tenant budgets in the gateway (0012).

## Consequences

- Pattern-based detection misses new phrasings; it is a signal and an audit trail, not the
  defense. The red-team questions in the evaluation suite measure whether the model followed
  an injection end to end.
- False positives cost little with `flag` (a warning the model sees); `drop` is stricter and
  can hide a real passage, so it is off by default.
- A model-based classifier (for example a small guard model on Groq) would catch more, at the
  cost of a model call per passage. The gateway makes it a small change.
