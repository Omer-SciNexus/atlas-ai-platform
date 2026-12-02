"""Search and questions over the tenant's documents.

These handlers take ``ShortTenantSessions``, not ``TenantSession``: the request-scoped
session would hold one pooled database connection for the whole request, also while the
embedding service, the reranker and the model are working (seconds to a minute). They open
short sessions around the database work only (see ``app.core.db``).
"""

import json
from collections.abc import AsyncIterator
from typing import Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.deps import CurrentPrincipal, ShortTenantSessions, TenantDb, require
from app.core.rbac import Permission
from app.core.security import Principal
from app.modules.audit import service as audit
from app.modules.conversations import service as conversations
from app.modules.conversations.models import ConversationMessage
from app.modules.gateway.gateway import CallContext, Gateway
from app.modules.guardrails import injection
from app.modules.llm.answers import AnswerGenerationError, AnswerGenerator
from app.modules.rag import service
from app.modules.rag.service import Answer, AnswerBuilder, StreamEvent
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
    save: bool = Field(
        default=True,
        description="Store the question and answer. With false nothing is stored, also when "
        "continuing a conversation: its earlier turns are still used to understand a follow-up.",
    )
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
    conversation_id: UUID | None = Field(
        description="The conversation the question and answer were stored in; null when not saved."
    )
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


@router.post(
    "/search",
    response_model=SearchResponse,
    dependencies=[_READ],
    responses={429: {"description": "Too many searches in the last minute."}},
)
async def search(
    request: Request, principal: CurrentPrincipal, db: ShortTenantSessions, body: SearchRequest
) -> SearchResponse:
    """Retrieval only: the passages that best match the query, best first. No model call."""
    # No model call, but an embedding and maybe a rerank: rate-limited per user.
    gateway: Gateway = request.app.state.gateway
    await gateway.admit_search(CallContext(principal.tenant_id, principal.subject, "search"))
    retriever: Retriever = request.app.state.retriever
    config = retrieval_config(request, body.top_k, mode=body.mode, rerank=body.rerank)
    result = await retriever.retrieve_in(db.session, body.query, config)
    return SearchResponse(
        results=[SourceOut(**service.source_payload(i, h)) for i, h in enumerate(result.hits)],
        mode=config.mode,
        reranked=result.reranked,
        timings_ms=result.timings,
    )


def _sse(event: StreamEvent) -> str:
    return f"event: {event.name}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


async def _save_answer(
    db: TenantDb, principal: Principal, conversation_id: UUID, answer: Answer
) -> None:
    if not answer.done:
        return  # failed or cut off: the question stays, without an answer
    async with db.session() as session:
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
    db: TenantDb,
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
            await _save_answer(db, principal, conversation_id, builder.answer)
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
    request: Request, principal: CurrentPrincipal, db: ShortTenantSessions, body: AskRequest
) -> Any:
    """Answer a question from the tenant's documents, with citations.

    Events when streaming: ``conversation`` (its id and the question used for retrieval),
    ``sources`` (the retrieved passages), then ``delta`` (answer text) and ``citation`` (a
    quote from a source that supports one segment of the answer), then ``done``. On failure
    after the stream has started: ``error``.
    """
    settings = request.app.state.settings
    gateway: Gateway = request.app.state.gateway
    ctx = CallContext(principal.tenant_id, principal.subject, "answer")
    generator: AnswerGenerator | None = gateway.answers(ctx)
    if generator is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Answer generation is not configured "
            f"(set ATLAS_{settings.answer_provider.upper()}_API_KEY)",
        )

    history: list[ConversationMessage] = []
    if body.conversation_id is not None:
        async with db.session() as session:
            conversation = await conversations.get(session, body.conversation_id)
            if conversation is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
            history = await conversations.messages(
                session, conversation.id, last=2 * settings.conversation_history_turns
            )
    # After the checks that need no model: a wrong conversation id does not use up the
    # user's requests for the minute.
    await gateway.admit(ctx)

    search_query = body.question
    if history:
        search_query = await conversations.standalone_question(gateway, ctx, history, body.question)

    retriever: Retriever = request.app.state.retriever
    retrieval: Retrieval = await retriever.retrieve_in(
        db.session, search_query, retrieval_config(request, body.top_k)
    )
    hits, suspicious = service.guard_passages(
        retrieval.hits, drop=settings.injection_action == "drop"
    )
    question_scan = injection.scan(body.question)

    # Where the question and answer are stored: the conversation that was continued, or a
    # new one. None when the caller asked not to save.
    conversation_id: UUID | None = None
    async with db.session() as session:
        if body.save:
            conversation_id = (
                body.conversation_id
                or (await conversations.create(session, principal, body.question)).id
            )
        # The question text is not stored in the audit log: it can hold personal data, and
        # the audit log is append-only. The conversation (private, deletable) keeps it.
        audit_conversation = conversation_id or body.conversation_id
        await audit.record(
            session,
            principal,
            "rag.asked",
            resource_type="conversation" if audit_conversation else None,
            resource_id=str(audit_conversation) if audit_conversation else None,
            details={
                "question_chars": len(body.question),
                "rewritten": search_query != body.question,
                "saved": conversation_id is not None,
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
            _sse_stream(db, principal, conversation_id, events()),
            media_type="text/event-stream",
            # Tell proxies (nginx, ALB) not to buffer or cache the stream.
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # No database connection is held while the model writes; the answer is saved after.
    try:
        answer = await service.collect_answer(events())
    except AnswerGenerationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    if conversation_id is not None:
        await _save_answer(db, principal, conversation_id, answer)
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
