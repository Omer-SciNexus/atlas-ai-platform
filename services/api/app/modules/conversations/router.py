from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict

from app.core.deps import TenantSession, require
from app.core.rbac import Permission
from app.modules.conversations import service

router = APIRouter(prefix="/v1/conversations", tags=["conversations"])

_READ = Depends(require(Permission.DOCUMENTS_READ))


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    search_query: str | None
    segments: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    grounded: bool | None
    model: str | None
    created_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


@router.get("", response_model=list[ConversationOut], dependencies=[_READ])
async def list_conversations(
    session: TenantSession, limit: Annotated[int, Query(ge=1, le=100)] = 30
) -> list[ConversationOut]:
    """The caller's own conversations, most recently active first."""
    return [ConversationOut.model_validate(c) for c in await service.list_recent(session, limit)]


@router.get("/{conversation_id}", response_model=ConversationDetail, dependencies=[_READ])
async def get_conversation(session: TenantSession, conversation_id: UUID) -> ConversationDetail:
    conversation = await service.get(session, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
    return ConversationDetail(
        **ConversationOut.model_validate(conversation).model_dump(),
        messages=[
            MessageOut.model_validate(m) for m in await service.messages(session, conversation_id)
        ],
    )


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_READ])
async def delete_conversation(session: TenantSession, conversation_id: UUID) -> Response:
    if not await service.remove(session, conversation_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
