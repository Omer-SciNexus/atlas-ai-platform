"""The Groq adapter, against a fake HTTP transport instead of the real API."""

import json
from typing import Any

import httpx
import pytest

from app.modules.llm.answers import (
    AnswerEvent,
    AnswerGenerationError,
    Citation,
    Finished,
    Passage,
    TextDelta,
    create_answer_generator,
)
from app.modules.llm.groq import (
    SYSTEM_PROMPT,
    URL,
    GroqAnswerGenerator,
    build_user_message,
)
from tests.support import make_settings

PASSAGES = [
    Passage('10-K "2025"', "Net interest income rose 12 percent to $4.2 billion in 2025."),
    Passage("Q3", "Deposits grew 3 percent."),
]


def _sse(*chunks: dict[str, Any]) -> bytes:
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def _content(text: str, finish: str | None = None) -> dict[str, Any]:
    return {
        "model": "openai/gpt-oss-120b",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}],
    }


class _Transport(httpx.AsyncBaseTransport):
    def __init__(self, status: int = 200, body: bytes = b"", error: Exception | None = None):
        self.status = status
        self.body = body
        self.error = error
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return httpx.Response(
            self.status, content=self.body, headers={"content-type": "text/event-stream"}
        )


def _generator(transport: _Transport) -> GroqAnswerGenerator:
    client = httpx.AsyncClient(transport=transport)
    return GroqAnswerGenerator("gsk-test", "openai/gpt-oss-120b", 8192, client)


async def _collect(generator: GroqAnswerGenerator) -> list[AnswerEvent]:
    return [e async for e in generator.stream_answer("How did income change?", PASSAGES)]


def test_passages_are_numbered_from_one_with_the_question_last() -> None:
    message = build_user_message("How did income change?", PASSAGES)
    assert message.startswith('<passage number="1" title="10-K &quot;2025&quot;">\n')
    assert '<passage number="2" title="Q3">\nDeposits grew 3 percent.\n</passage>' in message
    assert message.endswith("Question: How did income change?")


async def test_stream_becomes_text_and_checked_citations() -> None:
    transport = _Transport(
        body=_sse(
            {
                "model": "openai/gpt-oss-120b",
                "choices": [{"index": 0, "delta": {"role": "assistant"}}],
            },
            # Reasoning is streamed separately and is not part of the answer.
            {"choices": [{"index": 0, "delta": {"reasoning": "The passage says..."}}]},
            _content("Income rose 12 percent."),
            _content('<cite source="1">Net interest income rose'),
            _content(" 12 percent</cite>"),
            _content(" Deposits grew.", finish="stop"),
            {"choices": [], "x_groq": {"usage": {"prompt_tokens": 410, "completion_tokens": 52}}},
        )
    )

    events = await _collect(_generator(transport))

    assert events == [
        TextDelta(0, "Income rose 12 percent."),
        Citation(
            segment=0,
            passage_index=0,
            cited_text="Net interest income rose 12 percent",
            start_char=0,
            end_char=35,
        ),
        TextDelta(1, " Deposits grew."),
        Finished("openai/gpt-oss-120b", "stop", input_tokens=410, output_tokens=52),
    ]

    request = transport.requests[0]
    assert str(request.url) == URL
    assert request.headers["authorization"] == "Bearer gsk-test"
    body = json.loads(request.content)
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["stream"] is True
    assert body["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert body["messages"][1]["content"].endswith("Question: How did income change?")


async def test_a_filtered_answer_is_reported_as_a_refusal() -> None:
    transport = _Transport(body=_sse(_content("", finish="content_filter")))
    events = await _collect(_generator(transport))
    assert isinstance(events[-1], Finished)
    assert events[-1].refused


@pytest.mark.parametrize(
    ("status", "message"),
    [(429, "busy"), (503, "temporarily unavailable"), (401, "rejected"), (400, "rejected")],
)
async def test_api_failures_become_safe_messages(status: int, message: str) -> None:
    transport = _Transport(status=status, body=b'{"error": {"message": "secret detail"}}')
    with pytest.raises(AnswerGenerationError, match=message):
        await _collect(_generator(transport))


async def test_an_error_inside_the_stream_stops_the_answer() -> None:
    transport = _Transport(body=_sse(_content("Partial "), {"error": {"message": "overloaded"}}))
    with pytest.raises(AnswerGenerationError, match="temporarily unavailable"):
        await _collect(_generator(transport))


async def test_network_failure_becomes_a_safe_message() -> None:
    transport = _Transport(error=httpx.ConnectError("refused"))
    with pytest.raises(AnswerGenerationError, match="could not be reached"):
        await _collect(_generator(transport))


def test_groq_is_the_default_provider_and_needs_a_key() -> None:
    assert make_settings().answer_provider == "groq"
    assert create_answer_generator(make_settings()) is None
    generator = create_answer_generator(make_settings(groq_api_key="gsk-test"))
    assert isinstance(generator, GroqAnswerGenerator)
    assert generator.model == "openai/gpt-oss-120b"
