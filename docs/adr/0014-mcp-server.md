# 0014. Atlas is an MCP server, with the caller's identity and read tools only

Status: accepted (2026-11-27), amended by [0018](0018-hardening-after-review.md).

## Context

Teams want to use the company's knowledge from the tools they already use (Claude Desktop,
IDEs, their own agents). The Model Context Protocol is the common way for those clients to
call tools on a server.

## Decision

- The API serves MCP at `/mcp` (streamable HTTP, stateless, JSON responses) with the
  official Python SDK. Stateless means no session lives on the server, so any instance can
  answer any request.
- Tools: `list_documents`, `search_documents`, `ask_documents` (an answer with the quotes
  behind it) and `query_analytics`.
- **Same identity as the REST API.** Every request needs the same OIDC bearer token. A small
  ASGI wrapper verifies it with the API's token verifier and refuses the request with 401
  otherwise. Each tool checks the caller's permission and runs in a session bound to the
  caller's tenant, so row-level security applies exactly as for the REST API. Calls are
  audited and metered like any other.
- **Read only.** No tool sends anything out of Atlas. Write actions stay in the agent
  approval flow (0013), where a person sees them.
- Host-header (DNS rebinding) checks are off: they protect unauthenticated local servers,
  and every request here carries a token a rebinding page cannot have.

## Consequences

- A client needs a token from the identity provider. The MCP OAuth discovery flow (the
  server advertising its authorization server) is not implemented yet, so clients are
  configured with a token by hand.
- The SDK is at major version 2 (`MCPServer`, formerly `FastMCP`); the code follows that API.
