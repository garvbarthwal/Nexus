"""Persistent Telegram registration form and user profile."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("display_name", sa.String(100), nullable=True))
    op.add_column("users", sa.Column("address", sa.String(500), nullable=True))
    op.add_column("users", sa.Column("gender", sa.String(80), nullable=True))
    op.add_column("users", sa.Column("registration_step", sa.String(16), nullable=True))
    op.add_column("users", sa.Column("registration_completed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for name in ("registration_completed_at", "registration_step", "gender", "address", "display_name"):
        op.drop_column("users", name)
