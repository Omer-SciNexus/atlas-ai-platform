"""Rewriting a follow-up into a standalone question, and conversation titles."""

import uuid
from dataclasses import dataclass, field

import pytest

from app.modules.conversations.models import ConversationMessage
from app.modules.conversations.service import TITLE_CHARS, standalone_question, title_for
from app.modules.gateway.chat import ChatRequest, ChatResult, ModelError
from app.modules.gateway.gateway import CallContext, RateLimitedError

CTX = CallContext(uuid.uuid4(), "alice", "answer")


@dataclass
class FakeGateway:
    reply: str | Exception = "How did net interest income change in 2024?"
    chat_enabled: bool = True
    requests: list[tuple[CallContext, ChatRequest, str]] = field(default_factory=list)

    async def complete(
        self, ctx: CallContext, request: ChatRequest, *, route: str = "default", cache: bool = True
    ) -> ChatResult:
        self.requests.append((ctx, request, route))
        if isinstance(self.reply, Exception):
            raise self.reply
        return ChatResult(content=self.reply, model="m", input_tokens=1, output_tokens=1)


def message(role: str, content: str) -> ConversationMessage:
    return ConversationMessage(role=role, content=content)


HISTORY = [
    message("user", "How did net interest income change in 2025?"),
    message("assistant", "It rose 12 percent. " + "x" * 2000),
]


async def ask(gateway: FakeGateway, history: list[ConversationMessage], question: str) -> str:
    return await standalone_question(gateway, CTX, history, question)  # type: ignore[arg-type]


async def test_follow_up_is_rewritten_with_the_fast_route() -> None:
    gateway = FakeGateway()
    result = await ask(gateway, HISTORY, "And the year before?")
    assert result == "How did net interest income change in 2024?"
    ctx, request, route = gateway.requests[0]
    assert route == "fast"
    assert ctx.purpose == "rewrite"
    prompt = request.messages[-1].content
    assert "Last question: And the year before?" in prompt
    assert "User: How did net interest income change in 2025?" in prompt
    # Long earlier answers are shortened.
    assert "x" * 700 not in prompt


async def test_no_history_means_no_model_call() -> None:
    gateway = FakeGateway()
    assert await ask(gateway, [], "Hi?") == "Hi?"
    assert gateway.requests == []


async def test_chat_disabled_keeps_the_question() -> None:
    gateway = FakeGateway(chat_enabled=False)
    assert await ask(gateway, HISTORY, "And then?") == "And then?"
    assert gateway.requests == []


@pytest.mark.parametrize(
    "error", [ModelError("down", retryable=True), RateLimitedError("slow down", 5)]
)
async def test_failures_keep_the_question(error: Exception) -> None:
    assert await ask(FakeGateway(reply=error), HISTORY, "And then?") == "And then?"


@pytest.mark.parametrize("reply", ["", "   ", "word " * 200])
async def test_empty_or_rambling_rewrites_are_ignored(reply: str) -> None:
    assert await ask(FakeGateway(reply=reply), HISTORY, "And then?") == "And then?"


async def test_quotes_and_whitespace_are_stripped() -> None:
    rewritten = await ask(FakeGateway(reply='  "What were  deposits\nin 2024?"  '), HISTORY, "And?")
    assert rewritten == "What were deposits in 2024?"


def test_title_for() -> None:
    assert title_for("  What   was\nrevenue? ") == "What was revenue?"
    long = title_for("word " * 100)
    assert len(long) == TITLE_CHARS
    assert long.endswith("…")
