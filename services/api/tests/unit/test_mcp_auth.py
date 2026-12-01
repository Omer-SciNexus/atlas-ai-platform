"""The MCP server at /mcp: bearer authentication, the tool list, and the caller's identity.

To prove the token's principal reaches a tool (it travels in a context variable from the
authentication wrapper to the tool), ``list_documents`` is called with a fake session
factory installed after startup. The fake records the tenant each transaction is bound to;
finding the token's tenant there shows the tool ran as the caller, with no database needed.
"""

import json
import uuid
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.support import FakeIdP, make_settings

TENANT = uuid.uuid4()
ACCEPT = "application/json, text/event-stream"


class _Scalars:
    def all(self) -> list[Any]:
        return []


class _Begin:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Session:
    tenants: ClassVar[list[str]] = []

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def begin(self) -> _Begin:
        return _Begin()

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> None:
        if params and "tenant_id" in params:
            _Session.tenants.append(params["tenant_id"])

    async def scalars(self, statement: Any) -> _Scalars:
        return _Scalars()


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
def client(idp: FakeIdP) -> Iterator[TestClient]:
    settings = make_settings()
    app = create_app(settings)
    app.state.token_verifier = idp.verifier(settings)
    with TestClient(app) as c:
        app.state.sessionmaker = _Session
        yield c


def rpc(method: str, params: dict[str, Any], id_: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}


def headers(token: str | None) -> dict[str, str]:
    h = {"Accept": ACCEPT, "Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


INIT = rpc(
    "initialize",
    {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
)


@pytest.mark.parametrize("token", [None, "not-a-jwt"])
def test_requests_without_a_valid_token_are_refused(client: TestClient, token: str | None) -> None:
    resp = client.post("/mcp/", json=INIT, headers=headers(token))
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/problem+json")
    assert resp.headers["www-authenticate"] == "Bearer"


def test_initialize_and_list_tools(client: TestClient, idp: FakeIdP) -> None:
    token = idp.token(tenant_id=TENANT, roles=["viewer"])
    init = client.post("/mcp/", json=INIT, headers=headers(token))
    assert init.status_code == 200
    assert "instructions" in init.json()["result"]

    listed = client.post("/mcp/", json=rpc("tools/list", {}, 2), headers=headers(token))
    assert listed.status_code == 200
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert names == {"list_documents", "search_documents", "ask_documents", "query_analytics"}


def test_tool_runs_as_the_caller(client: TestClient, idp: FakeIdP) -> None:
    _Session.tenants = []
    token = idp.token(tenant_id=TENANT, roles=["viewer"])
    resp = client.post(
        "/mcp/",
        json=rpc("tools/call", {"name": "list_documents", "arguments": {}}, 3),
        headers=headers(token),
    )
    assert resp.status_code == 200
    result = resp.json()["result"]
    assert not result.get("isError"), json.dumps(result)
    assert _Session.tenants == [str(TENANT)]


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_both_paths_are_served_without_a_redirect(
    client: TestClient, idp: FakeIdP, path: str
) -> None:
    # MCP clients POST; a redirect would be dropped by some, and behind a TLS proxy it could
    # point at http://.
    token = idp.token(tenant_id=TENANT, roles=["viewer"])
    resp = client.post(path, json=INIT, headers=headers(token), follow_redirects=False)
    assert resp.status_code == 200
    assert client.post(path, json=INIT, follow_redirects=False).status_code == 401
