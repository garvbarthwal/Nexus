from datetime import datetime
from typing import Any, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ContentType = Literal["text", "document", "photo", "audio", "voice", "video", "sticker", "location", "contact", "other"]


class IncomingMessage(BaseModel):
    """Adapter-neutral input; no Telegram library objects cross this boundary."""
    telegram_user_id: int
    telegram_chat_id: int
    telegram_message_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    language_code: str | None = None
    content_type: ContentType
    content: str | None = None
    caption: str | None = None
    file_id: str | None = None
    file_unique_id: str | None = None
    attachment_metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime


class NormalizedMessage(IncomingMessage):
    user_id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"] = "user"
    document_context: dict[str, Any] | None = None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    conversation_id: UUID
    telegram_message_id: int | None
    role: Literal["user", "assistant"]
    content_type: ContentType
    content: str | None
    caption: str | None
    file_id: str | None
    file_unique_id: str | None
    metadata: dict[str, Any] = Field(validation_alias="message_metadata")
    delivery_status: Literal["received", "pending", "sent", "failed"]
    created_at: datetime


class ConversationStats(BaseModel):
    incoming_messages: int
    assistant_messages: int
    received_attachments: int
    account_created_at: datetime


class HealthResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    database: Literal["connected", "unavailable"]


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
