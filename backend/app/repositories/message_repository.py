from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Message
from app.schemas.message import NormalizedMessage

ATTACHMENT_TYPES = ("document", "photo", "audio", "voice", "video", "sticker")


class MessageRepository:
    def __init__(self, session: Session):
        self.session = session

    def by_telegram_id(self, conversation_id: UUID, telegram_message_id: int) -> Message | None:
        return self.session.scalar(select(Message).where(
            Message.conversation_id == conversation_id, Message.telegram_message_id == telegram_message_id))

    def get(self, message_id: UUID) -> Message | None:
        return self.session.get(Message, message_id)

    def latest_documents(self, conversation_id: UUID, limit: int = 10) -> list[Message]:
        return list(self.session.scalars(select(Message).where(
            Message.conversation_id == conversation_id, Message.role == "user", Message.content_type == "document",
            func.coalesce(Message.message_metadata["kind"].astext, "") != "registration_input",
        ).order_by(Message.created_at.desc(), Message.telegram_message_id.desc()).limit(limit)))

    def save_incoming(self, incoming: NormalizedMessage) -> Message:
        message = Message(
            conversation_id=incoming.conversation_id, telegram_message_id=incoming.telegram_message_id,
            role="user", content_type=incoming.content_type, content=incoming.content, caption=incoming.caption,
            file_id=incoming.file_id, file_unique_id=incoming.file_unique_id,
            message_metadata=incoming.attachment_metadata, delivery_status="received", created_at=incoming.timestamp,
        )
        self.session.add(message)
        self.session.flush()
        return message

    def save_outgoing(self, conversation_id: UUID, content: str, metadata: dict[str, Any]) -> Message:
        message = Message(conversation_id=conversation_id, role="assistant", content_type="text",
                          content=content, message_metadata=metadata, delivery_status="pending")
        self.session.add(message)
        self.session.flush()
        return message

    def update_delivery(self, message_id: UUID, status: str, telegram_message_id: int | None = None,
                        error: str | None = None) -> None:
        message = self.get(message_id)
        if message is None:
            return
        message.delivery_status = status
        if telegram_message_id is not None:
            message.telegram_message_id = telegram_message_id
        if error:
            message.message_metadata = {**message.message_metadata, "delivery_error": error}
        elif status == "sent" and "delivery_error" in message.message_metadata:
            message.message_metadata = {key: value for key, value in message.message_metadata.items() if key != "delivery_error"}

    def recent(self, conversation_id: UUID, limit: int, *, exclude_id: UUID | None = None) -> list[Message]:
        statement = select(Message).where(
            Message.conversation_id == conversation_id,
            Message.delivery_status.in_(("received", "sent")),
            func.coalesce(Message.message_metadata["kind"].astext, "").not_in(("history_dump", "stats")),
        )
        if exclude_id:
            statement = statement.where(Message.id != exclude_id)
        rows = self.session.scalars(statement.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit)).all()
        return list(reversed(rows))

    def page(self, conversation_id: UUID, limit: int, offset: int) -> tuple[list[Message], int]:
        where = Message.conversation_id == conversation_id
        rows = self.session.scalars(select(Message).where(where).order_by(Message.created_at, Message.id)
                                    .limit(limit).offset(offset)).all()
        total = self.session.scalar(select(func.count()).select_from(Message).where(where)) or 0
        return list(rows), total

    def response_context(self, conversation_id: UUID, limit: int, exclude_id: UUID) -> list[Message]:
        rows = self.session.scalars(select(Message).where(
            Message.conversation_id == conversation_id, Message.id != exclude_id,
            Message.delivery_status.in_(("received", "sent")),
            ~func.coalesce(Message.content, "").startswith("/"),
            func.coalesce(Message.message_metadata["kind"].astext, "").in_(("", "reply", "ai_reply", "task_scheduled", "task_error", "scheduled_notification")),
        ).order_by(Message.created_at.desc(), Message.id.desc()).limit(limit)).all()
        return list(reversed(rows))

    def counts(self, conversation_id: UUID) -> dict[str, int]:
        incoming, assistant, attachments = self.session.execute(select(
            func.count().filter(Message.role == "user"),
            func.count().filter(Message.role == "assistant"),
            func.count().filter((Message.role == "user") &
                                (Message.content_type.in_(ATTACHMENT_TYPES) | Message.file_id.is_not(None))),
        ).where(Message.conversation_id == conversation_id)).one()
        return {"incoming_messages": incoming, "assistant_messages": assistant, "received_attachments": attachments}

    def delete_history(self, conversation_id: UUID) -> None:
        self.session.execute(delete(Message).where(Message.conversation_id == conversation_id))
