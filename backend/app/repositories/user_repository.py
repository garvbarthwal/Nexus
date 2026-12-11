from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.models import User
from app.schemas.message import IncomingMessage


class UserRepository:
    def __init__(self, session: Session):
        self.session = session

    def by_telegram_id(self, telegram_user_id: int, *, lock: bool = False) -> User | None:
        statement = select(User).where(User.telegram_user_id == telegram_user_id)
        if lock:
            statement = statement.with_for_update()
        return self.session.scalar(statement)

    def get(self, user_id: UUID) -> User | None:
        return self.session.get(User, user_id)

    def upsert(self, incoming: IncomingMessage) -> User:
        now = utcnow()
        profile = {name: getattr(incoming, name) for name in ("username", "first_name", "last_name", "language_code")}
        statement = insert(User).values(telegram_user_id=incoming.telegram_user_id, **profile)
        statement = statement.on_conflict_do_update(
            index_elements=[User.telegram_user_id],
            set_={**profile, "updated_at": now, "last_active_at": now},
        ).returning(User)
        return self.session.scalars(statement, execution_options={"populate_existing": True}).one()

    def page(self, limit: int, offset: int) -> tuple[list[User], int]:
        rows = self.session.scalars(select(User).order_by(User.created_at, User.id).limit(limit).offset(offset)).all()
        total = self.session.scalar(select(func.count()).select_from(User)) or 0
        return list(rows), total
