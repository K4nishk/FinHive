"""each person's own daily share of the model calls, on a server database (lane ASKFIX, Q204).

Revision ID: 0016_ask_usage
Revises: 0015_hosted_key_state

One person could use up the whole day's Ask FinHive calls for everyone (C3 N5). The owner decided
(Q204) that each person has their own daily share, inside the deployment's total. On a server
database (Postgres) this makes `ask_usage` in schema `finhive`: one row per model call, with the
user id of the person whose question it was and the time. The service writes the row in the SAME
transaction, under the same lock, as the call's `spend_ledger` reservation (0014), so the person's
count and the total cannot disagree and two instances cannot both take someone's last call. An id
and a time: no name, email, question or amount.

It is a table of its own, not a column of `spend_ledger`, because `spend_ledger` is also the
desktop's per-key spend file, whose existing files must not need a new column.

SQLite does nothing: the desktop's spend file never counts per person. The table gets row-level
security on (as every table of the schema does, 0013). The downgrade drops it with its counts.
"""

import sqlalchemy as sa
from alembic import op

from loan_manager.infrastructure.database import row_security

revision = "0016_ask_usage"
down_revision = "0015_hosted_key_state"
branch_labels = None
depends_on = None

TABLE = "ask_usage"
INDEX = "ix_ask_usage_asked_by_created_at"


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    if TABLE not in sa.inspect(connection).get_table_names():
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("asked_by", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index(INDEX, TABLE, ["asked_by", "created_at"])
    row_security.enable_row_level_security(connection)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    if TABLE in sa.inspect(connection).get_table_names():
        op.drop_table(TABLE)
