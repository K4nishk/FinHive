"""refresh_tokens: the local provider's rotating refresh tokens (hashes only).

Revision ID: 0002_refresh_tokens
Revises: 0001_memberships
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_refresh_tokens"
down_revision = "0001_memberships"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Skip if create_all already made it (the ORM model is in Base.metadata).
    if "refresh_tokens" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "refresh_tokens",
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("used_at", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])


def downgrade() -> None:
    op.drop_table("refresh_tokens")
