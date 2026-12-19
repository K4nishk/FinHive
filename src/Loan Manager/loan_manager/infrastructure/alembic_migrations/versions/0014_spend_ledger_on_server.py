"""the spend meter's table on a server database (T5, T10; hosting lane H-FIX2).

Revision ID: 0014_spend_ledger_on_server
Revises: 0013_row_level_security

A hosted container's disk is lost at each restart, so the daily model-call cap cannot count in a
file (T5). On a server database (Postgres) the meter counts in `spend_ledger` of schema
`finhive`, the same table shape the per-key spend file has (`SpendLedgerModel`): id, turn id,
created-at, the reserved estimate and the settled cost. No name, amount or text.

SQLite does nothing: the desktop keeps its spend file. The table gets row-level security on
(as every table of the schema does, 0013). The downgrade drops it with its count.
"""

import sqlalchemy as sa
from alembic import op

from loan_manager.infrastructure.database import row_security

revision = "0014_spend_ledger_on_server"
down_revision = "0013_row_level_security"
branch_labels = None
depends_on = None

TABLE = "spend_ledger"


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    if TABLE not in sa.inspect(connection).get_table_names():
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("turn_id", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("reserved_usd", sa.String(24), nullable=False),
            sa.Column("settled_usd", sa.String(24), nullable=True),
        )
        op.create_index("ix_spend_ledger_turn_id", TABLE, ["turn_id"])
        op.create_index("ix_spend_ledger_created_at", TABLE, ["created_at"])
    row_security.enable_row_level_security(connection)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    if TABLE in sa.inspect(connection).get_table_names():
        op.drop_table(TABLE)
