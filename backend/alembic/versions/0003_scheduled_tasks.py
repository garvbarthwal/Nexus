"""Persistent scheduled notifications and worker heartbeats."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("timezone_name", sa.String(100), nullable=True))
    op.create_unique_constraint("uq_conversations_user_id", "conversations", ["user_id", "id"])
    op.create_table(
        "scheduled_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("source_message_id", sa.Uuid(), nullable=False),
        sa.Column("request_index", sa.Integer(), nullable=False),
        sa.Column("task_type", sa.String(32), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone_name", sa.String(100), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("outgoing_message_id", sa.Uuid()),
        sa.Column("last_error", sa.Text()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_scheduled_tasks"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_scheduled_tasks_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"], name="fk_scheduled_tasks_conversation_owner", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_message_id"], ["messages.id"], name="fk_scheduled_tasks_source_message_id_messages", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outgoing_message_id"], ["messages.id"], name="fk_scheduled_tasks_outgoing_message_id_messages", ondelete="SET NULL"),
        sa.UniqueConstraint("source_message_id", "request_index", name="uq_scheduled_tasks_source_index"),
        sa.UniqueConstraint("outgoing_message_id", name="uq_scheduled_tasks_outgoing"),
        sa.CheckConstraint("status IN ('pending', 'leased', 'sending', 'sent', 'failed', 'unknown', 'cancelled')", name="status"),
        sa.CheckConstraint("task_type = 'telegram_message'", name="task_type"),
        sa.CheckConstraint("attempts >= 0", name="attempts"),
    )
    op.create_index("ix_scheduled_tasks_due", "scheduled_tasks", ["status", "next_attempt_at", "id"])
    op.create_index("ix_scheduled_tasks_lease", "scheduled_tasks", ["status", "lease_expires_at"])
    op.create_index("ix_scheduled_tasks_user_created", "scheduled_tasks", ["user_id", "created_at"])
    op.create_index("ix_scheduled_tasks_conversation", "scheduled_tasks", ["conversation_id"])
    op.create_table(
        "worker_heartbeats",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_worker_heartbeats"),
    )
    op.create_index("ix_worker_heartbeats_last_seen", "worker_heartbeats", ["last_seen_at"])


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
    op.drop_table("scheduled_tasks")
    op.drop_constraint("uq_conversations_user_id", "conversations", type_="unique")
    op.drop_column("users", "timezone_name")
