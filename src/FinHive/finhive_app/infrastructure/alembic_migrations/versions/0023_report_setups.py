"""Saved report setups: `report_setups` (Q238).

Idempotent like 0020: a ledger that `create_all` already gave the table is left as it is. On
Postgres it gets row-level security. The downgrade drops it: a setup is typed again in a minute.
"""

import sqlalchemy as sa
from alembic import op

from finhive_app.infrastructure.database import row_security

revision = "0023_report_setups"
down_revision = "0022_membership_sign_in"
branch_labels = None
depends_on = None

TABLE = "report_setups"


def _exists() -> bool:
    return TABLE in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    connection = op.get_bind()
    if not _exists():
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("list_name", sa.String(10), nullable=False),
            sa.Column("name_ct", sa.LargeBinary(), nullable=False),
            sa.Column("mode", sa.String(10), nullable=False),
            sa.Column("interest_rate", sa.String(8), nullable=False),
            sa.Column("commission_rate", sa.String(8), nullable=False),
            sa.Column("commission_per", sa.String(5), nullable=False),
            sa.Column("period", sa.Integer(), nullable=False),
            sa.Column("unit", sa.String(6), nullable=False),
            sa.Column("tds", sa.Boolean(), nullable=False),
            sa.Column("key_version", sa.SmallInteger(), nullable=False),
        )
    if connection.dialect.name != "sqlite":
        row_security.enable_row_level_security(connection)


def downgrade() -> None:
    if _exists():
        op.drop_table(TABLE)
