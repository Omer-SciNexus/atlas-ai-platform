"""Stored conversations, and turning a follow-up into a question retrieval can use.

"And the year before?" finds nothing on its own. Before retrieval, a small model rewrites a
follow-up into a standalone question ("How did net interest income change in 2024?") from
the earlier turns. The answer model is then given that standalone question and the passages
it retrieved, so every answer is still grounded only in the documents. If the rewrite fails,
the original question is used: a worse search is better than no answer.
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Principal
from app.modules.conversations.models import Conversation, ConversationMessage
from app.modules.gateway.chat import ChatRequest, Message, ModelError
from app.modules.gateway.gateway import CallContext, Gateway, GatewayLimitError

log = structlog.get_logger(__name__)

TITLE_CHARS = 80
# An earlier answer is shortened to this before it goes into the rewrite prompt.
HISTORY_ANSWER_CHARS = 600

REWRITE_PROMPT = """\
You rewrite the last question of a conversation so that it can be understood without the \
conversation. It will be used as a search query over company documents.

Rules:
- Replace words like "it", "that", "they", "the year before" with what they refer to.
- Keep every name, number, date and term from the conversation that the question needs.
- If the question is already clear on its own, return it unchanged.
- Do not answer the question. Reply with the rewritten question only, on one line."""


def title_for(question: str) -> str:
    title = " ".join(question.split())
    return title if len(title) <= TITLE_CHARS else title[: TITLE_CHARS - 1].rstrip() + "…"


async def create(session: AsyncSession, principal: Principal, question: str) -> Conversation:
    conversation = Conversation(
        tenant_id=principal.tenant_id, owner_sub=principal.subject, title=title_for(question)
    )
    session.add(conversation)
    await session.flush()
    return conversation


async def get(session: AsyncSession, conversation_id: UUID) -> Conversation | None:
    # Row-level security returns only the caller's own conversations.
    return await session.get(Conversation, conversation_id)


async def list_recent(session: AsyncSession, limit: int) -> list[Conversation]:
    stmt = select(Conversation).order_by(Conversation.updated_at.desc()).limit(limit)
    return list((await session.scalars(stmt)).all())


async def messages(
    session: AsyncSession, conversation_id: UUID, *, last: int | None = None
) -> list[ConversationMessage]:
    stmt = select(ConversationMessage).where(ConversationMessage.conversation_id == conversation_id)
    if last is None:
        return list((await session.scalars(stmt.order_by(ConversationMessage.id))).all())
    newest = list(
        (await session.scalars(stmt.order_by(ConversationMessage.id.desc()).limit(last))).all()
    )
    return newest[::-1]


async def add_message(
    session: AsyncSession,
    principal: Principal,
    conversation_id: UUID,
    *,
    role: str,
    content: str,
    search_query: str | None = None,
    segments: list[dict[str, Any]] | None = None,
    sources: list[dict[str, Any]] | None = None,
    grounded: bool | None = None,
    model: str | None = None,
) -> None:
    session.add(
        ConversationMessage(
            tenant_id=principal.tenant_id,
            owner_sub=principal.subject,
            conversation_id=conversation_id,
            role=role,
            content=content,
            search_query=search_query,
            segments=segments or [],
            sources=sources or [],
            grounded=grounded,
            model=model,
        )
    )
    await session.execute(
        update(Conversation).where(Conversation.id == conversation_id).values(updated_at=func.now())
    )
    await session.flush()


async def remove(session: AsyncSession, conversation_id: UUID) -> bool:
    result = await session.execute(delete(Conversation).where(Conversation.id == conversation_id))
    return bool(getattr(result, "rowcount", 0))


def _history_text(history: Sequence[ConversationMessage]) -> str:
    lines = []
    for message in history:
        text = " ".join(message.content.split())
        if message.role == "assistant" and len(text) > HISTORY_ANSWER_CHARS:
            text = text[:HISTORY_ANSWER_CHARS] + "…"
        lines.append(f"{'User' if message.role == 'user' else 'Assistant'}: {text}")
    return "\n".join(lines)


async def standalone_question(
    gateway: Gateway, ctx: CallContext, history: Sequence[ConversationMessage], question: str
) -> str:
    if not history or not gateway.chat_enabled:
        return question
    request = ChatRequest(
        messages=[
            Message("system", REWRITE_PROMPT),
            Message(
                "user",
                f"Conversation so far:\n{_history_text(history)}\n\nLast question: {question}",
            ),
        ],
        max_tokens=1_024,
        reasoning_effort="low",
    )
    try:
        result = await gateway.complete(ctx.for_purpose("rewrite"), request, route="fast")
    except (ModelError, GatewayLimitError) as exc:
        log.warning("conversations.rewrite_failed", error=str(exc))
        return question
    rewritten = " ".join(result.content.split()).strip("\"' ")
    # A reply that is empty or far longer than a question is not a rewrite.
    if not rewritten or len(rewritten) > max(400, 3 * len(question)):
        return question
    return rewritten
