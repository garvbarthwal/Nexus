from uuid import UUID

from sqlalchemy.orm import Session

from app.models import Conversation
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.user_repository import UserRepository


def require_owner(session: Session, conversation_id: UUID, telegram_user_id: int,
                  telegram_chat_id: int) -> Conversation:
    # Match incoming processing's user -> conversation lock order when clearing a profile.
    user = UserRepository(session).by_telegram_id(telegram_user_id, lock=True)
    conversation = ConversationRepository(session).get(conversation_id, lock=True)
    if conversation is None or conversation.telegram_chat_id != telegram_chat_id:
        raise PermissionError("Conversation not found")
    if user is None or user.id != conversation.user_id:
        raise PermissionError("Conversation ownership mismatch")
    return conversation
