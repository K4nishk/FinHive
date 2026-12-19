"""the hosted key's rotation date and reminder state on a server database (lane KEYDUE, Q199).

Revision ID: 0015_hosted_key_state
Revises: 0014_spend_ledger_on_server

The hosted key is rotated once a year (H-Q31) and the owner must not have to remember it. On a
server database (Postgres) this makes `hosted_key_state` in schema `finhive`: one row with the day
the key was last rotated, the key version, which email reminders went for the current due date,
and the owner's reminder addresses as one encrypted value (`reminder_addresses_ct`; personal data).
The service writes the first row at its first hosted start; `tools.rotate_server_key` writes the
date.

SQLite does nothing: the desktop keeps its key file and its 90 days. The table gets row-level
security on (as every table of the schema does, 0013). The downgrade drops it with its row.
"""

import sqlalchemy as sa
from alembic import op

from loan_manager.infrastructure.database import row_security

revision = "0015_hosted_key_state"
down_revision = "0014_spend_ledger_on_server"
branch_labels = None
depends_on = None

TABLE = "hosted_key_state"


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    if TABLE not in sa.inspect(connection).get_table_names():
        op.create_table(
            TABLE,
            sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
            sa.Column("rotated_on", sa.Date(), nullable=False),
            sa.Column("rotated_key_version", sa.SmallInteger(), nullable=False),
            sa.Column("reminders_due_on", sa.Date(), nullable=True),
            sa.Column("reminders_sent", sa.String(64), nullable=False, server_default=""),
            sa.Column("reminder_addresses_ct", sa.LargeBinary(), nullable=True),
            sa.Column("key_version", sa.SmallInteger(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("id = 1", name="hosted_key_state_one_row_ck"),
        )
    row_security.enable_row_level_security(connection)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    if TABLE in sa.inspect(connection).get_table_names():
        op.drop_table(TABLE)
