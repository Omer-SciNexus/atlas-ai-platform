import json
from collections.abc import AsyncIterator
from typing import Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.db import tenant_session
from app.core.deps import CurrentPrincipal, TenantSession, require
from app.core.rbac import Permission
from app.core.security import Principal
from app.modules.audit import service as audit
from app.modules.conversations import service as conversations
from app.modules.gateway.gateway import CallContext, Gateway
from app.modules.guardrails import injection
from app.modules.llm.answers import AnswerGenerationError, AnswerGenerator
from app.modules.rag import service
from app.modules.rag.service import AnswerBuilder, StreamEvent
from app.modules.retrieval.service import Retrieval, RetrievalConfig, Retriever

router = APIRouter(prefix="/v1", tags=["rag"])
log = structlog.get_logger(__name__)

_READ = Depends(require(Permission.DOCUMENTS_READ))


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=50)
    mode: Literal["vector", "keyword", "hybrid"] | None = Field(
        default=None, description="Defaults to the server setting (hybrid)."
    )
    rerank: bool = Field(default=True, description="Rerank when a reranker is configured.")


class SourceOut(BaseModel):
    index: int
    chunk_id: UUID
    document_id: UUID
    document_title: str
    heading: str | None
    page: int | None
    score: float
    content: str


class SearchResponse(BaseModel):
    results: list[SourceOut]
    mode: str
    reranked: bool
    timings_ms: dict[str, float]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: UUID | None = Field(
        default=None,
        description="Continue this conversation. A follow-up is rewritten into a standalone "
        "question before retrieval. Without it, a new conversation is started.",
    )
    save: bool = Field(default=True, description="Store the question and answer.")
    top_k: int | None = Field(default=None, ge=1, le=20)
    stream: bool = Field(
        default=True,
        description="true: server-sent events as the answer is written. false: one JSON body.",
    )


class CitationOut(BaseModel):
    source: int = Field(description="Index into `sources`.")
    document_id: UUID
    document_title: str
    page: int | None
    cited_text: str
    start_char: int
    end_char: int


class SegmentOut(BaseModel):
    text: str
    citations: list[CitationOut]


class AskResponse(BaseModel):
    answer: str
    segments: list[SegmentOut]
    sources: list[SourceOut]
    grounded: bool = Field(description="True when at least one statement cites a source.")
    model: str | None
    usage: dict[str, int] | None
    conversation_id: UUID | None
    search_query: str = Field(description="The question retrieval used, after any rewrite.")


def retrieval_config(request: Request, top_k: int | None, **overrides: Any) -> RetrievalConfig:
    settings = request.app.state.settings
    values: dict[str, Any] = {
        "mode": settings.retrieval_mode,
        "top_k": top_k or settings.retrieval_top_k,
        "candidates": settings.retrieval_candidates,
        "min_score": settings.retrieval_min_score,
    }
    values.update({k: v for k, v in overrides.items() if v is not None})
    return RetrievalConfig(**values)


@router.post("/search", response_model=SearchResponse, dependencies=[_READ])
async def search(request: Request, session: TenantSession, body: SearchRequest) -> SearchResponse:
    """Retrieval only: the passages that best match the query, best first. No model call."""
    retriever: Retriever = request.app.state.retriever
    config = retrieval_config(request, body.top_k, mode=body.mode, rerank=body.rerank)
    result = await retriever.retrieve(session, body.query, config)
    return SearchResponse(
        results=[SourceOut(**service.source_payload(i, h)) for i, h in enumerate(result.hits)],
        mode=config.mode,
        reranked=result.reranked,
        timings_ms=result.timings,
    )


def _sse(event: StreamEvent) -> str:
    return f"event: {event.name}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


async def _save_answer(
    request: Request, principal: Principal, conversation_id: UUID, builder: AnswerBuilder
) -> None:
    answer = builder.answer
    if not answer.done:
        return  # failed or cut off: the question stays, without an answer
    async with tenant_session(
        request.app.state.sessionmaker, principal.tenant_id, principal.subject
    ) as session:
        await conversations.add_message(
            session,
            principal,
            conversation_id,
            role="assistant",
            content=answer.text,
            segments=[{"text": s.text, "citations": s.citations} for s in answer.segments],
            sources=answer.sources,
            grounded=bool(answer.done.get("grounded")),
            model=answer.done.get("model"),
        )


async def _sse_stream(
    request: Request,
    principal: Principal,
    conversation_id: UUID | None,
    events: AsyncIterator[StreamEvent],
) -> AsyncIterator[str]:
    builder = AnswerBuilder()
    try:
        async for event in events:
            builder.add(event)
            yield _sse(event)
    except AnswerGenerationError as exc:
        # The 200 response has already started, so the failure is reported in the stream.
        yield _sse(StreamEvent("error", {"detail": str(exc)}))
    except Exception:
        log.exception("rag.stream_failed")
        yield _sse(StreamEvent("error", {"detail": "Internal server error"}))
    if conversation_id is not None:
        try:
            await _save_answer(request, principal, conversation_id, builder)
        except Exception:
            log.exception("rag.save_answer_failed")


_SSE_EXAMPLE = (
    'event: conversation\ndata: {"conversation_id": "...", "search_query": "..."}\n\n'
    'event: sources\ndata: {"sources": [...]}\n\n'
    'event: delta\ndata: {"segment": 0, "text": "Revenue rose 12%"}\n\n'
    'event: citation\ndata: {"segment": 0, "source": 2, "cited_text": "...", ...}\n\n'
    'event: done\ndata: {"grounded": true, "model": "...", "usage": {...}}\n\n'
)


@router.post(
    "/ask",
    response_model=AskResponse,
    dependencies=[_READ],
    responses={
        200: {"content": {"text/event-stream": {"example": _SSE_EXAMPLE}}},
        404: {"description": "The conversation does not exist or is not yours."},
        429: {"description": "Rate limit or the tenant's daily AI budget reached."},
        503: {"description": "Answer generation is not configured or the model is unavailable."},
    },
)
async def ask(
    request: Request, principal: CurrentPrincipal, session: TenantSession, body: AskRequest
) -> Any:
    """Answer a question from the tenant's documents, with citations.

    Events when streaming: ``conversation`` (its id and the question used for retrieval),
    ``sources`` (the retrieved passages), then ``delta`` (answer text) and ``citation`` (a
    quote from a source that supports one segment of the answer), then ``done``. On failure
    after the stream has started: ``error``.
    """
    gateway: Gateway = request.app.state.gateway
    ctx = CallContext(principal.tenant_id, principal.subject, "answer")
    generator: AnswerGenerator | None = gateway.answers(ctx)
    if generator is None:
        provider = request.app.state.settings.answer_provider
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Answer generation is not configured (set ATLAS_{provider.upper()}_API_KEY)",
        )
    await gateway.admit(ctx)

    conversation_id: UUID | None = None
    search_query = body.question
    if body.conversation_id is not None:
        conversation = await conversations.get(session, body.conversation_id)
        if conversation is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
        conversation_id = conversation.id
        history = await conversations.messages(
            session,
            conversation.id,
            last=2 * request.app.state.settings.conversation_history_turns,
        )
        search_query = await conversations.standalone_question(gateway, ctx, history, body.question)
    elif body.save:
        conversation_id = (await conversations.create(session, principal, body.question)).id

    retriever: Retriever = request.app.state.retriever
    retrieval: Retrieval = await retriever.retrieve(
        session, search_query, retrieval_config(request, body.top_k)
    )
    hits, suspicious = service.guard_passages(
        retrieval.hits, drop=request.app.state.settings.injection_action == "drop"
    )
    question_scan = injection.scan(body.question)

    # The question text is not stored in the audit log: it can hold personal data, and the
    # audit log is append-only. The conversation (private to its owner, deletable) keeps it.
    await audit.record(
        session,
        principal,
        "rag.asked",
        resource_type="conversation" if conversation_id else None,
        resource_id=str(conversation_id) if conversation_id else None,
        details={
            "question_chars": len(body.question),
            "rewritten": search_query != body.question,
            "chunk_ids": [str(h.chunk_id) for h in hits],
            "reranked": retrieval.reranked,
            "suspicious_chunk_ids": [str(h.chunk_id) for h in suspicious],
            "question_injection_score": question_scan.score,
        },
    )
    if conversation_id is not None:
        await conversations.add_message(
            session,
            principal,
            conversation_id,
            role="user",
            content=body.question,
            search_query=search_query if search_query != body.question else None,
        )

    async def events() -> AsyncIterator[StreamEvent]:
        yield StreamEvent(
            "conversation",
            {
                "conversation_id": str(conversation_id) if conversation_id else None,
                "search_query": search_query,
            },
        )
        async for event in service.answer_events(generator, search_query, hits):
            yield event

    if body.stream:
        return StreamingResponse(
            _sse_stream(request, principal, conversation_id, events()),
            media_type="text/event-stream",
            # Tell proxies (nginx, ALB) not to buffer or cache the stream.
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    try:
        answer = await service.collect_answer(events())
    except AnswerGenerationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    if conversation_id is not None:
        await conversations.add_message(
            session,
            principal,
            conversation_id,
            role="assistant",
            content=answer.text,
            segments=[{"text": s.text, "citations": s.citations} for s in answer.segments],
            sources=answer.sources,
            grounded=bool(answer.done.get("grounded")),
            model=answer.done.get("model"),
        )
    return AskResponse(
        answer=answer.text,
        segments=[
            SegmentOut(text=s.text, citations=[CitationOut(**c) for c in s.citations])
            for s in answer.segments
        ],
        sources=[SourceOut(**s) for s in answer.sources],
        grounded=bool(answer.done.get("grounded")),
        model=answer.done.get("model"),
        usage=answer.done.get("usage"),
        conversation_id=conversation_id,
        search_query=search_query,
    )
