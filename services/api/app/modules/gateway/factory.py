"""Build the gateway from settings."""

import httpx
import redis.asyncio as redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.modules.gateway.chat import ChatModel, OpenAICompatibleChat
from app.modules.gateway.counters import CounterStore, MemoryCounterStore, RedisCounterStore
from app.modules.gateway.gateway import Gateway, NamedAnswerGenerator, UsageRecorder
from app.modules.llm.answers import create_claude_generator
from app.modules.llm.groq import URL as GROQ_CHAT_URL
from app.modules.llm.groq import GroqAnswerGenerator

GROQ_BASE_URL = GROQ_CHAT_URL.removesuffix("/chat/completions")


def _unique(models: list[str]) -> list[str]:
    return list(dict.fromkeys(m for m in models if m))


def answer_chain(settings: Settings, client: httpx.AsyncClient) -> list[NamedAnswerGenerator]:
    """The models that may write an answer, in the order they are tried."""
    if settings.answer_provider == "groq":
        if settings.groq_api_key is None:
            return []
        key = settings.groq_api_key.get_secret_value()
        return [
            (
                f"groq:{model}",
                GroqAnswerGenerator(key, model, settings.groq_max_tokens, client),
            )
            for model in _unique([settings.groq_model, *settings.groq_fallback_models])
        ]
    # The Claude SDK brings its own HTTP client; Gateway.aclose closes it.
    claude = create_claude_generator(settings)
    return [] if claude is None else [(f"anthropic:{settings.chat_model}", claude)]


def chat_routes(settings: Settings, client: httpx.AsyncClient) -> dict[str, list[ChatModel]]:
    """Routes for single-reply calls. They need Groq (free), whatever writes the answers."""
    if settings.groq_api_key is None:
        return {}
    key = settings.groq_api_key.get_secret_value()

    def groq(model: str) -> ChatModel:
        return OpenAICompatibleChat(
            provider="groq", base_url=GROQ_BASE_URL, api_key=key, model=model, client=client
        )

    main = _unique([settings.groq_model, *settings.groq_fallback_models])
    fast = _unique([settings.groq_fast_model, *main])
    return {"default": [groq(m) for m in main], "fast": [groq(m) for m in fast]}


def counter_store(client: "redis.Redis | None") -> CounterStore:
    return MemoryCounterStore() if client is None else RedisCounterStore(client)


def create_gateway(
    settings: Settings,
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    redis_client: "redis.Redis | None",
) -> Gateway:
    return Gateway(
        settings=settings,
        counters=counter_store(redis_client),
        usage=UsageRecorder(sessionmaker),
        routes=chat_routes(settings, http),
        answer_chain=answer_chain(settings, http),
    )
