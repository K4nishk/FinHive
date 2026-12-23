"""memberships: who may do what (ARB D-19 item 7).

Revision ID: 0001_memberships
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_memberships"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The ORM model is in Base.metadata, so a ledger opened by the desktop may
    # already have the table from create_all. Do nothing in that case.
    if "memberships" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "memberships",
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("org_name", sa.String(200), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "org_id"),
        sa.CheckConstraint("role IN ('viewer', 'bookkeeper', 'owner')", name="ck_memberships_role"),
    )


def downgrade() -> None:
    op.drop_table("memberships")
