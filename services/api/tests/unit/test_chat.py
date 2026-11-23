"""The OpenAI-compatible chat client against a fake transport, and the chat message types."""

import json
from typing import Any

import httpx
import pytest

from app.modules.gateway.chat import (
    ChatRequest,
    ChatResult,
    Message,
    ModelError,
    OpenAICompatibleChat,
    ToolCall,
    ToolSpec,
)

TOOL = ToolSpec("lookup", "Look something up.", {"type": "object", "properties": {}})


def chat(handler: Any) -> OpenAICompatibleChat:
    return OpenAICompatibleChat(
        provider="groq",
        base_url="https://api.test/openai/v1/",
        api_key="k",
        model="m-1",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def reply(**message: Any) -> dict[str, Any]:
    return {
        "model": "m-1-served",
        "choices": [{"message": {"role": "assistant", **message}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
    }


def test_name_and_minimal_payload() -> None:
    client = chat(lambda r: httpx.Response(200))
    assert client.name == "groq:m-1"
    payload = client.payload(ChatRequest(messages=[Message("user", "hi")]))
    assert payload == {
        "model": "m-1",
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.0,
        "max_completion_tokens": 4096,
    }


def test_payload_with_tools_json_and_effort() -> None:
    assistant = Message("assistant", "", tool_calls=(ToolCall("c1", "lookup", {"q": "x", "n": 2}),))
    payload = chat(lambda r: httpx.Response(200)).payload(
        ChatRequest(
            messages=[assistant, Message("tool", '{"ok": true}', tool_call_id="c1")],
            tools=[TOOL],
            json_output=True,
            reasoning_effort="low",
        )
    )
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "description": TOOL.description,
                "parameters": TOOL.parameters,
            },
        }
    ]
    assert payload["tool_choice"] == "auto"
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["reasoning_effort"] == "low"
    wire_call = payload["messages"][0]["tool_calls"][0]
    assert wire_call["type"] == "function"
    # Arguments go over the wire as a JSON string.
    assert isinstance(wire_call["function"]["arguments"], str)
    assert json.loads(wire_call["function"]["arguments"]) == {"q": "x", "n": 2}
    assert payload["messages"][1]["tool_call_id"] == "c1"


async def test_completion_is_parsed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=reply(
                content="hello",
                tool_calls=[
                    {"id": "t1", "function": {"name": "lookup", "arguments": '{"q": "a"}'}},
                    {"function": {"name": "lookup", "arguments": ""}},
                    {"id": "t3", "function": {"name": "lookup", "arguments": {"q": "b"}}},
                ],
            ),
        )

    result = await chat(handler).complete(ChatRequest(messages=[Message("user", "hi")]))
    assert str(seen[0].url) == "https://api.test/openai/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer k"
    assert result.content == "hello"
    assert result.model == "m-1-served"
    assert (result.input_tokens, result.output_tokens) == (11, 7)
    assert result.finish_reason == "stop"
    assert result.tool_calls == (
        ToolCall("t1", "lookup", {"q": "a"}),
        ToolCall("call_1", "lookup", {}),
        ToolCall("t3", "lookup", {"q": "b"}),
    )


async def test_null_content_and_missing_usage() -> None:
    result = await chat(
        lambda r: httpx.Response(
            200, json={"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}
        )
    ).complete(ChatRequest(messages=[Message("user", "hi")]))
    assert result.content == ""
    assert result.model == "m-1"
    assert result.input_tokens == 0


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(429, True), (500, True), (503, True), (408, True), (413, True), (400, False), (401, False)],
)
async def test_status_errors(status: int, retryable: bool) -> None:
    with pytest.raises(ModelError) as info:
        await chat(lambda r: httpx.Response(status, json={})).complete(
            ChatRequest(messages=[Message("user", "hi")])
        )
    assert info.value.retryable is retryable


async def test_transport_error_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(ModelError) as info:
        await chat(handler).complete(ChatRequest(messages=[Message("user", "hi")]))
    assert info.value.retryable


@pytest.mark.parametrize(
    "body",
    [
        {"choices": []},
        {"nothing": 1},
        reply(content="x", tool_calls=[{"function": {"name": "f", "arguments": "[1, 2]"}}]),
        reply(content="x", tool_calls=[{"function": {"name": "f", "arguments": "{bad"}}]),
    ],
)
async def test_malformed_reply_is_a_retryable_error(body: dict[str, Any]) -> None:
    with pytest.raises(ModelError) as info:
        await chat(lambda r: httpx.Response(200, json=body)).complete(
            ChatRequest(messages=[Message("user", "hi")])
        )
    assert info.value.retryable


def test_message_round_trip() -> None:
    messages = [
        Message("system", "rules"),
        Message("assistant", "", tool_calls=(ToolCall("a", "lookup", {"x": [1]}),)),
        Message("tool", "{}", tool_call_id="a"),
    ]
    for message in messages:
        assert Message.from_dict(message.to_dict()) == message
    assert Message.from_dict({"role": "user", "content": None}).content == ""


def test_cache_payload_reflects_every_field() -> None:
    base = ChatRequest(messages=[Message("user", "hi")])
    variants = [
        ChatRequest(messages=[Message("user", "hi!")]),
        ChatRequest(messages=base.messages, tools=[TOOL]),
        ChatRequest(messages=base.messages, json_output=True),
        ChatRequest(messages=base.messages, temperature=0.5),
        ChatRequest(messages=base.messages, max_tokens=5),
        ChatRequest(messages=base.messages, reasoning_effort="high"),
    ]
    assert all(v.cache_payload() != base.cache_payload() for v in variants)


@pytest.mark.parametrize(
    "content",
    ['{"a": 1}', '  {"a": 1}\n', '```json\n{"a": 1}\n```', '```\n{"a": 1}\n```'],
)
def test_result_json_tolerates_fences(content: str) -> None:
    assert ChatResult(content=content, model="m", input_tokens=0, output_tokens=0).json() == {
        "a": 1
    }


def test_result_json_raises_value_error_on_text() -> None:
    with pytest.raises(ValueError, match="Expecting value"):
        ChatResult(content="sorry", model="m", input_tokens=0, output_tokens=0).json()
