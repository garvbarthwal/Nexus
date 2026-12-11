from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models import Conversation


class ConversationRepository:
    def __init__(self, session: Session):
        self.session = session

    def by_chat_id(self, chat_id: int) -> Conversation | None:
        return self.session.scalar(select(Conversation).where(Conversation.telegram_chat_id == chat_id))

    def get(self, conversation_id: UUID, *, lock: bool = False) -> Conversation | None:
        statement = select(Conversation).where(Conversation.id == conversation_id)
        if lock:
            statement = statement.with_for_update()
        return self.session.scalar(statement)

    def get_or_create(self, user_id: UUID, chat_id: int) -> Conversation:
        self.session.execute(insert(Conversation).values(user_id=user_id, telegram_chat_id=chat_id)
                             .on_conflict_do_nothing(index_elements=[Conversation.telegram_chat_id]))
        conversation = self.session.scalars(
            select(Conversation).where(Conversation.telegram_chat_id == chat_id).with_for_update()
        ).one()
        if conversation.user_id != user_id:
            raise PermissionError("Conversation ownership mismatch")
        conversation.updated_at = utcnow()
        return conversation

    def page_for_user(self, user_id: UUID, limit: int, offset: int) -> tuple[list[Conversation], int]:
        where = Conversation.user_id == user_id
        rows = self.session.scalars(select(Conversation).where(where).order_by(Conversation.created_at, Conversation.id)
                                    .limit(limit).offset(offset)).all()
        total = self.session.scalar(select(func.count()).select_from(Conversation).where(where)) or 0
        return list(rows), total
