"""drop spend_ledger from the ledger (decision Q38; wave 3, lane W0).

Revision ID: 0007_drop_ledger_spend_table
Revises: 0006_agent_turn_feedback_note

Q38 moved both spend caps to one spend FILE per API key, outside every ledger
(`infrastructure/llm/spend_store.py`). The ledger's own `spend_ledger` table (made by 0004)
has been unused since, and its rows are not read by anything, so it goes.

The spend FILE keeps the same table: `SpendLedgerModel` now sits on its own declarative base
(`SpendBase`), so no ledger metadata knows it, `create_all` of a ledger cannot make it again,
and `spend_store.py` still creates it in the spend file.

Downgrade puts back the EMPTY table with its two indexes, as 0004 made it: the dropped rows
are not restored (they are not read by anything either).
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_drop_ledger_spend_table"
down_revision = "0006_agent_turn_feedback_note"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "spend_ledger" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("spend_ledger")  # its indexes go with it


def downgrade() -> None:
    if "spend_ledger" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "spend_ledger",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("turn_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("reserved_usd", sa.String(24), nullable=False),
            sa.Column("settled_usd", sa.String(24), nullable=True),
        )
    existing = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("spend_ledger")}
    for name, column in (
        ("ix_spend_ledger_turn_id", "turn_id"),
        ("ix_spend_ledger_created_at", "created_at"),
    ):
        if name not in existing:
            op.create_index(name, "spend_ledger", [column])
