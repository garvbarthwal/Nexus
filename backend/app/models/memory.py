from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utcnow


class MemoryNode(Base):
    __tablename__ = "memory_nodes"
    __table_args__ = (
        UniqueConstraint("user_id", "key", name="uq_memory_nodes_user_key"),
        UniqueConstraint("user_id", "id", name="uq_memory_nodes_user_id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(512))
    label: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemoryEdge(Base):
    __tablename__ = "memory_edges"
    __table_args__ = (
        ForeignKeyConstraint(["user_id", "subject_id"], ["memory_nodes.user_id", "memory_nodes.id"],
                             name="fk_memory_edges_subject", ondelete="CASCADE"),
        ForeignKeyConstraint(["user_id", "object_id"], ["memory_nodes.user_id", "memory_nodes.id"],
                             name="fk_memory_edges_object", ondelete="CASCADE"),
        UniqueConstraint("user_id", "subject_id", "relation", "object_id", name="uq_memory_edges_fact"),
        Index("ix_memory_edges_user_active_updated", "user_id", "active", "updated_at"),
        Index("ix_memory_edges_user_object", "user_id", "object_id"),
        Index("ix_memory_edges_source_message_id", "source_message_id"),
        Index("ix_memory_edges_search", text("to_tsvector('simple', search_text)"), postgresql_using="gin"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    subject_id: Mapped[UUID]
    relation: Mapped[str] = mapped_column(String(32))
    object_id: Mapped[UUID]
    source_message_id: Mapped[UUID] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    evidence: Mapped[str] = mapped_column(Text)
    search_text: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
