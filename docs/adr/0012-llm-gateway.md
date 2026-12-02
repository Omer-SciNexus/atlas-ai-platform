# 0012. All model calls go through one gateway in the API

Status: accepted (2026-11-24), amended by [0018](0018-hardening-after-review.md).

## Context

By Phase 3 several features call models: answers, rewriting follow-up questions, writing
SQL, agent steps and the evaluation judge. On a free tier, one tenant or one runaway agent
can use the whole rate limit, a model can be retired without notice (0009), and nobody can
say which feature spent the tokens.

## Decision

A gateway module (`app/modules/gateway`) is the only path to a model. It is a library inside
the API, not a separate service.

- **Routes.** A route is an ordered list of models: `default` (the main model, then the
  fallbacks) and `fast` (a small model first). Answers have their own list because they
  stream.
- **Fallback.** A rate limit, a 5xx or a timeout moves to the next model. A 4xx does not:
  every model would refuse the same request. A streamed answer can fall back only until the
  first word has been sent.
- **Circuit breaker.** After 3 failures in a row a model is skipped for 30 seconds, so a dead
  provider does not add its timeout to every request.
- **Admission.** Before a user's request starts: a per-user rate limit (20 model-backed
  requests per minute) and a per-tenant daily token budget (2 million). Both answer 429 with
  `Retry-After`.
- **Cache.** Requests with temperature 0 are cached for an hour, keyed by tenant, route and
  the full request. The tenant is part of the key, so a cached reply cannot cross tenants.
  Agent steps are not cached.
- **Metering.** Every call writes a row to `llm_usage` (tenant, user, purpose, model,
  tokens, latency, outcome) in its own short transaction, so a failed answer is metered too.
  The table is append-only and behind row-level security. `GET /v1/usage` reports it.
- **State.** Counters and the cache are in Redis when it is configured, otherwise in the
  process. If Redis fails, the rate limit is skipped (logged) and the budget is read from
  `llm_usage` instead: a cache outage must not stop every question.

## Consequences

- One place to change models, add a provider or tighten limits, and one table that answers
  "who used what".
- The budget counts tokens, not money: the default models are free. A price table per model
  would turn it into a cost budget.
- In-process counters are per instance. With more than one API instance, Redis is required
  for the limits to hold.
- A separate gateway service (LiteLLM, Portkey) would give the same features to other
  services. Atlas has one service that calls models, so a library avoids a network hop and
  another thing to deploy.
