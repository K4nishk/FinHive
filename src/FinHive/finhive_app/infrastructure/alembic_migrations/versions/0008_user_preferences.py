"""user_preferences (wave 3, lane W0, for lane W-P; API-12).

Revision ID: 0008_user_preferences
Revises: 0007_drop_ledger_spend_table

One row per person: their theme and the colour they chose for each status. The key is the
person's `user_id`, and the API only ever reads or writes the caller's own row. No name,
group or amount goes in it, so nothing here is encrypted. `row_version` is the same
optimistic-concurrency integer as on the loan tables (Q43).

Idempotent: a ledger that `create_all` already gave the table (the ORM model is in
`Base.metadata`) is left alone.
"""

import sqlalchemy as sa
from alembic import op

revision = "0008_user_preferences"
down_revision = "0007_drop_ledger_spend_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "user_preferences" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "user_preferences",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("theme", sa.String(16), nullable=True),
        sa.Column("status_colours", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    if "user_preferences" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("user_preferences")
