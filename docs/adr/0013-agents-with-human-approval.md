# 0013. Agents: a LangGraph loop, read tools run, write tools wait for a second person

Status: accepted (2026-11-27), amended by [0018](0018-hardening-after-review.md).

## Context

Phase 4 lets a model act: look things up, query data, and send messages or CRM notes. The
model's input includes documents and query results that anyone could have written, so it can
be steered by text inside them (prompt injection). A send cannot be taken back.

## Decision

- **The loop is a LangGraph graph**: model, then tools, then model again, until the model
  gives a final answer, a write needs approval, or 8 model turns have passed. LangGraph is
  used here because the model chooses the next step; plain RAG (0001, Phase 1) stays plain
  Python.
- **Two kinds of tools.** `read` tools (`search_documents`, `query_analytics`) run at once,
  inside Atlas, with the caller's tenant. `write` tools (`send_slack_message`,
  `create_crm_note`) never run on the model's say-so: the call is stored as an action with
  status `pending_approval` and the run stops.
- **A person approves the exact arguments.** Approving needs `agents:approve` (admin and
  owner), and by default the person who started the run may not approve its actions
  (separation of duties). Approving sends the action; rejecting tells the model why. When
  the last waiting action is decided, the run continues. Each decision is audited.
- **Data-loss prevention before approval.** The outbound text is scanned (0016). Card
  numbers, social security numbers and bank account numbers block the action outright; other
  personal data is shown to the approver as a warning.
- **State is ours, not LangGraph's.** A paused run is resumed from `agent_runs.messages`, in
  Postgres under row-level security. LangGraph's checkpoint tables have no tenant column and
  no RLS, so they would be the one place tenant data is not isolated by the database. The
  graph holds no state between requests, so any API instance can resume any run.
- **Connectors write to an outbox first.** Every sent action is recorded in
  `connector_outbox` (append-only). Without a Slack webhook configured, that sandbox record
  is the only effect, which is what the demo uses.
- A decision locks the run row, and an approved action is marked `approved` before it is
  sent, so two approvers cannot send it twice and exactly one decision resumes the run.

## Consequences

- An injected instruction can at most make the agent propose an action a person then sees
  in full. It cannot send anything by itself.
- Runs are synchronous in the request (typically 5–30 seconds). Long runs would move to the
  job queue (0005) with the same state table.
- No real HubSpot connector yet; the CRM tool writes to the outbox. Adding one means one
  function in `agents/tools.py`.
