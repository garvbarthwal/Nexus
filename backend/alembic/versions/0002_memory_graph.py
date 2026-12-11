"""Add a user-scoped, evidence-backed memory graph."""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "memory_nodes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(512), nullable=False),
        sa.Column("label", sa.String(160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_memory_nodes"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_memory_nodes_user_id_users", ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "key", name="uq_memory_nodes_user_key"),
        sa.UniqueConstraint("user_id", "id", name="uq_memory_nodes_user_id"),
    )
    op.create_table(
        "memory_edges",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("relation", sa.String(32), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("source_message_id", sa.Uuid(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_memory_edges"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_memory_edges_user_id_users", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id", "subject_id"], ["memory_nodes.user_id", "memory_nodes.id"], name="fk_memory_edges_subject", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id", "object_id"], ["memory_nodes.user_id", "memory_nodes.id"], name="fk_memory_edges_object", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_message_id"], ["messages.id"], name="fk_memory_edges_source_message_id_messages", ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "subject_id", "relation", "object_id", name="uq_memory_edges_fact"),
    )
    op.create_index("ix_memory_edges_user_active_updated", "memory_edges", ["user_id", "active", "updated_at"])
    op.create_index("ix_memory_edges_user_object", "memory_edges", ["user_id", "object_id"])
    op.create_index("ix_memory_edges_source_message_id", "memory_edges", ["source_message_id"])
    op.create_index("ix_memory_edges_search", "memory_edges", [sa.text("to_tsvector('simple', search_text)")], postgresql_using="gin")


def downgrade() -> None:
    op.drop_table("memory_edges")
    op.drop_table("memory_nodes")
