"""Provider-neutral chat completion: the types every non-streaming model call uses.

Answers stream through ``AnswerGenerator`` (``app.modules.llm``). Everything else (rewriting
a follow-up question, writing SQL, choosing an agent's next step, judging an answer in the
evaluation suite) is one request and one reply, possibly with tool calls or JSON output.
``ChatModel`` is that call; ``OpenAICompatibleChat`` implements it for Groq, and for any other
OpenAI-compatible endpoint.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx
import structlog

log = structlog.get_logger(__name__)

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    # For role "tool": the call this message answers.
    tool_call_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            data["tool_calls"] = [
                {"id": c.id, "name": c.name, "arguments": c.arguments} for c in self.tool_calls
            ]
        if self.tool_call_id:
            data["tool_call_id"] = self.tool_call_id
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        return cls(
            role=data["role"],
            content=data.get("content") or "",
            tool_calls=tuple(
                ToolCall(c["id"], c["name"], dict(c["arguments"]))
                for c in data.get("tool_calls") or []
            ),
            tool_call_id=data.get("tool_call_id"),
        )


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    # JSON Schema of the arguments object.
    parameters: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChatRequest:
    messages: Sequence[Message]
    tools: Sequence[ToolSpec] = ()
    # Ask for a single JSON object as the reply.
    json_output: bool = False
    temperature: float = 0.0
    max_tokens: int = 4_096
    # For reasoning models: "low" keeps small tasks quick and cheap.
    reasoning_effort: Literal["low", "medium", "high"] | None = None

    def cache_payload(self) -> dict[str, Any]:
        return {
            "messages": [m.to_dict() for m in self.messages],
            "tools": [[t.name, t.description, t.parameters] for t in self.tools],
            "json": self.json_output,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "effort": self.reasoning_effort,
        }


@dataclass(frozen=True, slots=True)
class ChatResult:
    content: str
    model: str
    input_tokens: int
    output_tokens: int
    finish_reason: str | None = None
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)

    def json(self) -> Any:
        """The reply parsed as JSON. Tolerates a fenced block around it."""
        text = self.content.strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text.removeprefix("json").strip()
        return json.loads(text)


class ModelError(Exception):
    """A model call failed. ``retryable`` means another model may succeed (rate limit, outage);
    otherwise the request itself is wrong and every model would refuse it."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class ChatModel(Protocol):
    @property
    def name(self) -> str:
        """Provider and model, for example ``groq:openai/gpt-oss-120b``."""
        ...

    async def complete(self, request: ChatRequest) -> ChatResult: ...


class OpenAICompatibleChat:
    def __init__(
        self,
        *,
        provider: str,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.AsyncClient,
        timeout: float = 60.0,
    ) -> None:
        self._provider = provider
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout = timeout

    @property
    def name(self) -> str:
        return f"{self._provider}:{self._model}"

    def payload(self, request: ChatRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [_wire_message(m) for m in request.messages],
            "temperature": request.temperature,
            "max_completion_tokens": request.max_tokens,
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in request.tools
            ]
            payload["tool_choice"] = "auto"
        if request.json_output:
            payload["response_format"] = {"type": "json_object"}
        if request.reasoning_effort:
            payload["reasoning_effort"] = request.reasoning_effort
        return payload

    async def complete(self, request: ChatRequest) -> ChatResult:
        try:
            response = await self._client.post(
                self._url,
                json=self.payload(request),
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=httpx.Timeout(self._timeout, connect=10.0),
            )
        except httpx.TransportError as exc:
            raise ModelError(f"{self.name} unreachable", retryable=True) from exc
        if response.status_code != 200:
            status = response.status_code
            log.warning("gateway.model_status", model=self.name, status=status)
            # 429 and 5xx: another model may well work. 4xx: the request is wrong.
            # 413 (request too large for this model's limit) may fit a model with a
            # larger window.
            retryable = status in (408, 409, 413, 429) or status >= 500
            raise ModelError(f"{self.name} returned {status}", retryable=retryable)
        try:
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
            usage = body.get("usage") or {}
            calls = tuple(
                ToolCall(
                    id=str(c.get("id") or f"call_{i}"),
                    name=c["function"]["name"],
                    arguments=_arguments(c["function"].get("arguments")),
                )
                for i, c in enumerate(message.get("tool_calls") or [])
            )
            return ChatResult(
                content=message.get("content") or "",
                model=str(body.get("model") or self._model),
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                finish_reason=choice.get("finish_reason"),
                tool_calls=calls,
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelError(f"{self.name} sent an unexpected reply", retryable=True) from exc


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("tool arguments are not an object")
    return parsed


def _wire_message(message: Message) -> dict[str, Any]:
    data: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        data["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
            }
            for c in message.tool_calls
        ]
    if message.tool_call_id:
        data["tool_call_id"] = message.tool_call_id
    return data
