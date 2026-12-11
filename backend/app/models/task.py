from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utcnow


class ScheduledTask(Base):
    __tablename__ = "scheduled_tasks"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
                             name="fk_scheduled_tasks_conversation_owner", ondelete="CASCADE"),
        UniqueConstraint("source_message_id", "request_index", name="uq_scheduled_tasks_source_index"),
        UniqueConstraint("outgoing_message_id", name="uq_scheduled_tasks_outgoing"),
        CheckConstraint("status IN ('pending', 'leased', 'sending', 'sent', 'failed', 'unknown', 'cancelled')", name="status"),
        CheckConstraint("task_type = 'telegram_message'", name="task_type"),
        CheckConstraint("attempts >= 0", name="attempts"),
        Index("ix_scheduled_tasks_due", "status", "next_attempt_at", "id"),
        Index("ix_scheduled_tasks_lease", "status", "lease_expires_at"),
        Index("ix_scheduled_tasks_user_created", "user_id", "created_at"),
        Index("ix_scheduled_tasks_conversation", "conversation_id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID]
    source_message_id: Mapped[UUID] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    request_index: Mapped[int] = mapped_column(Integer)
    task_type: Mapped[str] = mapped_column(String(32), default="telegram_message")
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    timezone_name: Mapped[str] = mapped_column(String(100))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outgoing_message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    __table_args__ = (Index("ix_worker_heartbeats_last_seen", "last_seen_at"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
