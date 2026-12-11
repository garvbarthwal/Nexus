from sqlalchemy.orm import Session

from app.models import User
from app.repositories.user_repository import UserRepository
from app.schemas.message import IncomingMessage


def identify_user(session: Session, incoming: IncomingMessage) -> User:
    return UserRepository(session).upsert(incoming)
