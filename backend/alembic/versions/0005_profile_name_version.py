"""Track profile name corrections without overwriting them with older memories."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("profile_name_updated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("profile_name_message_id", sa.BigInteger(), nullable=True))
    op.execute("UPDATE users SET profile_name_updated_at = updated_at WHERE display_name IS NOT NULL")


def downgrade() -> None:
    op.drop_column("users", "profile_name_message_id")
    op.drop_column("users", "profile_name_updated_at")
