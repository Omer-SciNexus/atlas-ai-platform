"""Settings added for phases 2-7, and the per-user binding of a tenant transaction."""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.db import set_tenant
from tests.support import make_settings


def test_empty_redis_url_turns_redis_off() -> None:
    assert make_settings(redis_url="").redis_url is None
    assert make_settings().redis_url is not None


def test_voyage_reranker_needs_the_voyage_key() -> None:
    with pytest.raises(ValidationError, match="voyage reranker"):
        make_settings(rerank_provider="voyage")
    assert make_settings(rerank_provider="voyage", voyage_api_key="k").rerank_provider == "voyage"


def test_defaults_for_the_new_phases() -> None:
    settings = make_settings()
    assert settings.retrieval_mode == "hybrid"
    assert settings.rerank_provider == "none"
    assert settings.blob_store == "local"
    assert settings.embedded_worker is False
    assert settings.mcp_enabled is True
    assert settings.injection_action == "flag"
    assert settings.agent_require_second_person is True
    assert settings.oidc_roles_claim == "roles"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("retrieval_mode", "semantic"),
        ("rerank_provider", "cohere"),
        ("blob_store", "s3"),
        ("injection_action", "block"),
    ],
)
def test_unknown_choices_are_refused(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{field: value})


class _RecordingSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, statement: Any, params: dict[str, Any]) -> None:
        self.calls.append((str(statement), params))


async def test_set_tenant_binds_tenant_and_user() -> None:
    session = _RecordingSession()
    tenant = uuid.uuid4()
    await set_tenant(session, tenant, "alice")  # type: ignore[arg-type]
    sql, params = session.calls[0]
    assert "set_config('app.tenant_id', :tenant_id, true)" in sql
    assert "set_config('app.user_sub', :user_sub, true)" in sql
    assert params == {"tenant_id": str(tenant), "user_sub": "alice"}


async def test_background_work_binds_no_user() -> None:
    session = _RecordingSession()
    await set_tenant(session, uuid.uuid4())  # type: ignore[arg-type]
    # Empty reads back as NULL through app_current_user_sub(), so no private rows match.
    assert session.calls[0][1]["user_sub"] == ""
