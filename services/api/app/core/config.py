"""Application settings, loaded from environment variables prefixed with ``ATLAS_``.

Every value has a safe local default so the service runs against ``docker compose``
without extra setup. Secrets are ``SecretStr`` so they never appear in logs or reprs.
"""

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def project_roots(config_file: Path) -> tuple[Path, Path]:
    """Return (api_root, repo_root) for this file's location.

    Uses ``.parent`` rather than ``.parents[n]`` so a shallow layout (the Docker image puts the
    API at ``/app``, making the "repo root" ``/``) still works instead of raising IndexError.
    """
    api_root = config_file.resolve().parent.parent.parent
    return api_root, api_root.parent.parent


# Resolved from this file, not the working directory, so `.env` is found no matter where the
# process starts (repo root, services/api, an IDE, a container).
API_ROOT, REPO_ROOT = project_roots(Path(__file__))


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ATLAS_",
        # Later files win: the repo-root .env (documented in .env.example) overrides
        # services/api/.env.
        env_file=(API_ROOT / ".env", REPO_ROOT / ".env"),
        extra="ignore",
    )

    env: Environment = Environment.LOCAL
    service_name: str = "atlas-api"
    log_level: str = "INFO"
    log_json: bool = False

    # Runtime role (no BYPASSRLS, not the table owner) so row-level security applies.
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://atlas_app:atlas_app@localhost:5432/atlas"
    )
    # Owner role, used only by migrations and provisioning scripts.
    migration_database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://atlas:atlas@localhost:5432/atlas"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_statement_timeout_ms: int = 15_000
    # Postgres ends a transaction left idle (open, but no statement running) for this long, so
    # a request that forgot to close one cannot keep a pooled connection forever.
    db_idle_in_transaction_timeout_ms: int = 120_000

    # Optional. Without Redis, rate limits, budgets and the response cache are kept in the
    # process, which is enough for one instance.
    redis_url: SecretStr | None = SecretStr("redis://localhost:6379/0")

    oidc_issuer: str = "http://localhost:8080/realms/atlas"
    oidc_audience: str = "atlas-api"
    oidc_jwks_url: str | None = None
    oidc_algorithms: list[str] = ["RS256"]
    oidc_jwks_cache_seconds: int = 600
    oidc_tenant_claim: str = "tenant_id"
    # A flat list of role names. Keycloak's realm_access.roles is always read as well.
    # Auth0 needs a namespaced claim, for example "https://atlas.demo/roles".
    oidc_roles_claim: str = "roles"

    cors_origins: list[str] = ["http://localhost:3000"]

    # ---- Documents and ingestion ----
    # Uploaded files, keyed by tenant and document id. Local disk now; a free object store in
    # the deploy phase.
    blob_dir: Path = REPO_ROOT / "data" / "blobs"
    max_upload_bytes: int = 25 * 1024 * 1024
    chunk_size_chars: int = 1600
    chunk_overlap_chars: int = 200
    worker_concurrency: int = 2
    worker_poll_seconds: float = 1.0
    ingestion_max_attempts: int = 3
    # A job still "running" after this long is assumed to belong to a dead worker.
    ingestion_lock_timeout_seconds: int = 600

    # ---- Embeddings ----
    # "hash" is a keyless lexical embedder for local development and tests. It finds
    # passages that share words with the question, not passages that share meaning.
    embedding_provider: Literal["hash", "voyage"] = "hash"
    # The voyage-4 family is covered by Voyage's free allowance (200M tokens per account).
    embedding_model: str = "voyage-4"
    voyage_api_key: SecretStr | None = None

    # ---- Retrieval and answers ----
    retrieval_top_k: int = 8
    # Chunks scoring below this cosine similarity are not shown to the model.
    retrieval_min_score: float = 0.0
    # "hybrid" runs vector and keyword search and fuses the two rankings; "vector" is the
    # Phase 1 behavior. See docs/adr/0010.
    retrieval_mode: Literal["vector", "hybrid"] = "hybrid"
    # How many passages each search returns before fusion and reranking.
    retrieval_candidates: int = 30
    # "voyage" reorders the fused candidates with a cross-encoder (free allowance, same key
    # as the embeddings). "none" keeps the fused order.
    rerank_provider: Literal["none", "voyage"] = "none"
    rerank_model: str = "rerank-2.5"
    # Earlier turns of a conversation used to rewrite a follow-up into a standalone question.
    conversation_history_turns: int = 6
    # "groq" is the default: an open-weight model on Groq's free tier, with citations checked
    # by Atlas. "anthropic" uses Claude and its built-in citations (paid).
    answer_provider: Literal["groq", "anthropic"] = "groq"
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-120b"
    # Includes the model's reasoning tokens, which Groq counts as output.
    groq_max_tokens: int = 8_192
    anthropic_api_key: SecretStr | None = None
    chat_model: str = "claude-opus-5-5"
    chat_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    chat_max_tokens: int = 16_000

    # ---- LLM gateway (docs/adr/0012) ----
    # Tried in order after the main model when it is rate-limited or down.
    groq_fallback_models: list[str] = ["openai/gpt-oss-20b"]
    # Small, quick jobs: rewriting a follow-up question, choosing an agent's next step.
    groq_fast_model: str = "openai/gpt-oss-20b"
    # Tokens (input + output) one tenant may use per UTC day. 0 means no limit.
    gateway_daily_token_budget: int = 2_000_000
    # Model-backed requests (ask, analytics, agent steps) one user may start per minute.
    gateway_user_requests_per_minute: int = 20
    # Searches (/v1/search) one user may run per minute. Each costs an embedding and maybe a
    # rerank, but no model tokens, so the limit is looser and counted apart from questions.
    gateway_search_requests_per_minute: int = 60
    # Identical deterministic requests are answered from the cache for this long.
    gateway_cache_ttl_seconds: int = 3600
    # A model that fails this many times in a row is skipped for the cooldown.
    gateway_breaker_failures: int = 3
    gateway_breaker_cooldown_seconds: float = 30.0

    # ---- Analytics: questions answered with SQL (docs/adr/0015) ----
    analytics_max_rows: int = 200
    analytics_statement_timeout_ms: int = 5_000

    # ---- Agents (docs/adr/0013) ----
    agent_max_steps: int = 8
    # The person who started a run may not approve its actions (separation of duties).
    agent_require_second_person: bool = True
    # An approved action that has not finished sending after this long is settled (the
    # process sending it most likely stopped): executed if the outbox shows it went out,
    # failed otherwise. Its run can then continue.
    agent_send_timeout_minutes: int = 10
    # Optional real connectors. Without them, actions go to the sandbox outbox.
    slack_webhook_url: SecretStr | None = None
    # MCP server at /mcp (docs/adr/0014).
    mcp_enabled: bool = True

    # ---- Guardrails (docs/adr/0016) ----
    # Retrieved passages that look like prompt injection: "flag" shows them to the model
    # with a warning, "drop" leaves them out.
    injection_action: Literal["flag", "drop"] = "flag"

    # ---- Deployment (docs/adr/0017) ----
    # "postgres" keeps uploaded files in the database, for hosts without a shared disk.
    blob_store: Literal["local", "postgres"] = "local"
    # Run the ingestion worker inside the API process (one-container hosting).
    embedded_worker: bool = False

    @field_validator("redis_url", mode="before")
    @classmethod
    def _empty_redis_url_is_none(cls, value: object) -> object:
        # ATLAS_REDIS_URL= (empty) turns Redis off; counters then live in the process.
        return None if value == "" else value

    @property
    def is_production(self) -> bool:
        return self.env in {Environment.STAGING, Environment.PRODUCTION}

    @property
    def jwks_url(self) -> str:
        # Keycloak's JWKS path. Other IdPs set ATLAS_OIDC_JWKS_URL explicitly.
        return self.oidc_jwks_url or f"{self.oidc_issuer.rstrip('/')}/protocol/openid-connect/certs"

    @model_validator(mode="after")
    def _check_production_safety(self) -> "Settings":
        if self.is_production:
            if "atlas_app:atlas_app@" in self.database_url.get_secret_value():
                raise ValueError("Default database credentials are not allowed outside local/test")
            if "atlas:atlas@" in self.migration_database_url.get_secret_value():
                raise ValueError(
                    "Default migration database credentials are not allowed outside local/test"
                )
            if not self.log_json:
                raise ValueError("ATLAS_LOG_JSON must be true outside local/test")
            if any(
                alg.upper().startswith("HS") or alg.lower() == "none"
                for alg in self.oidc_algorithms
            ):
                raise ValueError("Only asymmetric JWT algorithms are allowed in production")
            if self.embedding_provider == "hash":
                raise ValueError("The hash embedder is for local/test only; use a real model")
        if self.embedding_provider == "voyage" and self.voyage_api_key is None:
            raise ValueError("ATLAS_VOYAGE_API_KEY is required when the provider is voyage")
        if self.rerank_provider == "voyage" and self.voyage_api_key is None:
            raise ValueError("ATLAS_VOYAGE_API_KEY is required for the voyage reranker")
        if not 0 <= self.chunk_overlap_chars < self.chunk_size_chars:
            raise ValueError("Chunk overlap must be smaller than the chunk size")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
