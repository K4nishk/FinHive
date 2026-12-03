"""the spend ledger and agent_turns.partly_unpriced (#85, ARB D-19 item 17).

Revision ID: 0004_spend_ledger_and_unpriced_flag
Revises: 0003_metrics_and_owner_edits

Adds a nullable flag column to `agent_turns` (in place, never a table rebuild,
so no encrypted byte is touched) and the `spend_ledger` table that every cloud
model call reserves against before it is sent.

Run it before anything writes or reads these through the ORM: `main.py`
Step 3d (`Container.upgrade_ledger`) does, and so must any other entry point.
Every step checks first, so a ledger that `create_all` already gave the column
or the table is left alone, and a rerun is a no-op. The spend ledger is also in
`ALEMBIC_ONLY_TABLES`, so `create_all` never races Alembic to create it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_spend_ledger_and_unpriced_flag"
down_revision = "0003_metrics_and_owner_edits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    # `agent_turns` may be absent on a brand-new ledger that Alembic ran against
    # before create_all (it is then created with the column by the model).
    if "agent_turns" in tables and "partly_unpriced" not in {
        c["name"] for c in inspector.get_columns("agent_turns")
    }:
        op.add_column("agent_turns", sa.Column("partly_unpriced", sa.Boolean(), nullable=True))

    if "spend_ledger" not in tables:
        op.create_table(
            "spend_ledger",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("turn_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("reserved_usd", sa.String(24), nullable=False),
            sa.Column("settled_usd", sa.String(24), nullable=True),
        )

    # Their own step: a table made without its indexes still gets them.
    fresh = sa.inspect(op.get_bind())
    existing = {i["name"] for i in fresh.get_indexes("spend_ledger")}
    for name, column in (
        ("ix_spend_ledger_turn_id", "turn_id"),
        ("ix_spend_ledger_created_at", "created_at"),
    ):
        if name not in existing:
            op.create_index(name, "spend_ledger", [column])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "spend_ledger" in tables:
        op.drop_table("spend_ledger")
    if "agent_turns" in tables and "partly_unpriced" in {
        c["name"] for c in inspector.get_columns("agent_turns")
    }:
        # SQLite 3.35+ drops a column in place; batch mode would rebuild the
        # table and so touch encrypted rows, which this migration must not do.
        op.drop_column("agent_turns", "partly_unpriced")
