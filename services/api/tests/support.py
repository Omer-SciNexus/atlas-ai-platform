"""Test helpers: a local signing key that stands in for the identity provider."""

import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.core.config import Environment, Settings
from app.core.security import JwksCache, TokenVerifier
from app.modules.gateway.chat import ChatRequest, ChatResult, ToolCall
from app.modules.llm.answers import (
    AnswerEvent,
    AnswerGenerationError,
    Citation,
    Finished,
    Passage,
    TextDelta,
)

ISSUER = "https://idp.test/realms/atlas"
AUDIENCE = "atlas-api"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "env": Environment.TEST,
        "oidc_issuer": ISSUER,
        "oidc_audience": AUDIENCE,
        "redis_url": "redis://127.0.0.1:1/0",  # nothing listens here; readiness reports it
        "log_level": "WARNING",
    }
    values.update(overrides)
    # Never read the developer's .env: a real key or provider there would change the tests.
    return Settings(_env_file=None, **values)


@dataclass
class SigningKey:
    kid: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    private_key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )

    def public_jwk(self) -> dict[str, Any]:
        jwk: dict[str, Any] = RSAAlgorithm.to_jwk(self.private_key.public_key(), as_dict=True)
        jwk.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        return jwk


@dataclass
class FakeIdP:
    keys: list[SigningKey] = field(default_factory=lambda: [SigningKey()])
    fetch_count: int = 0

    async def fetch_jwks(self) -> dict[str, Any]:
        self.fetch_count += 1
        return {"keys": [k.public_jwk() for k in self.keys]}

    def verifier(self, settings: Settings, *, min_refresh_seconds: float = 10.0) -> TokenVerifier:
        cache = JwksCache(self.fetch_jwks, ttl_seconds=600, min_refresh_seconds=min_refresh_seconds)
        return TokenVerifier(settings, cache)

    def token(
        self,
        *,
        sub: str | None = None,
        tenant_id: uuid.UUID | str | None = None,
        roles: list[str] | None = None,
        email: str | None = None,
        expires_in: int = 300,
        key: SigningKey | None = None,
        **claims: Any,
    ) -> str:
        now = int(time.time())
        payload: dict[str, Any] = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": sub or f"user-{uuid.uuid4().hex[:8]}",
            "iat": now,
            "exp": now + expires_in,
            "realm_access": {"roles": roles if roles is not None else ["viewer"]},
            "email": email,
        }
        if tenant_id is not None:
            payload["tenant_id"] = str(tenant_id)
        payload.update(claims)
        signer = key or self.keys[0]
        return jwt.encode(
            payload, signer.private_key, algorithm="RS256", headers={"kid": signer.kid}
        )


def minimal_pdf(pages: list[str]) -> bytes:
    """Build a small, valid PDF with one line of text per page (ASCII only)."""
    objects: list[bytes] = []
    page_ids = [4 + 2 * i for i in range(len(pages))]
    kids = " ".join(f"{i} 0 R" for i in page_ids)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for index, text in enumerate(pages):
        escaped = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {page_ids[index] + 1} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


@dataclass
class ScriptedAnswerGenerator:
    """Stands in for the model: answers with one cited sentence per call.

    It quotes the start of the first passage, as the real API would, so tests can check
    that citations are mapped back to the right document and position.
    """

    calls: list[tuple[str, list[Passage]]] = field(default_factory=list)
    refuse: bool = False
    fail: bool = False

    async def stream_answer(
        self, question: str, passages: Sequence[Passage]
    ) -> AsyncIterator[AnswerEvent]:
        self.calls.append((question, list(passages)))
        if self.fail:
            raise AnswerGenerationError("The model is temporarily unavailable.")
        yield TextDelta(0, "According to the documents, ")
        quote = passages[0].text[:30]
        yield TextDelta(1, "this is ")
        yield Citation(segment=1, passage_index=0, cited_text=quote, start_char=0, end_char=30)
        yield TextDelta(1, "the answer.")
        yield Finished(
            model="scripted",
            stop_reason="refusal" if self.refuse else "end_turn",
            input_tokens=100,
            output_tokens=20,
            refused=self.refuse,
        )


def chat_reply(content: str = "", *tool_calls: tuple[str, dict[str, Any]]) -> ChatResult:
    """A model reply, optionally calling tools: ``chat_reply("", ("search_documents", {...}))``."""
    return ChatResult(
        content=content,
        model="scripted-chat",
        input_tokens=50,
        output_tokens=10,
        finish_reason="tool_calls" if tool_calls else "stop",
        tool_calls=tuple(
            ToolCall(id=f"call_{uuid.uuid4().hex[:8]}", name=name, arguments=args)
            for name, args in tool_calls
        ),
    )


@dataclass
class ScriptedChat:
    """Stands in for the chat model behind the gateway. Replies in order; the last one repeats.

    A reply may be a function of the request, for replies that depend on what the model saw.
    """

    replies: list[ChatResult | Callable[[ChatRequest], ChatResult]]
    requests: list[ChatRequest] = field(default_factory=list)
    name: str = "scripted:chat"

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return reply(request) if callable(reply) else reply
