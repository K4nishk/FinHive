"""The security record and FinHive's own secrets: `security_events`, `app_secrets` (Q246, Q247).
And each person's text sizes, two columns on `user_preferences`.

Idempotent like 0023: a ledger that `create_all` already gave the tables is left as it is. On
Postgres they get row-level security. The downgrade drops both: the AI key is pasted again.
"""

import sqlalchemy as sa
from alembic import op

from finhive_app.infrastructure.database import row_security

revision = "0024_security_record"
down_revision = "0023_report_setups"
branch_labels = None
depends_on = None


SIZES = ("value_size", "heading_size")


def _preference_columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("user_preferences")}


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    connection = op.get_bind()
    present = _tables()
    if "security_events" not in present:
        op.create_table(
            "security_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("at", sa.DateTime(), nullable=False),
            sa.Column("action", sa.String(24), nullable=False),
            sa.Column("user_id", sa.String(64), nullable=True),
        )
    if "app_secrets" not in present:
        op.create_table(
            "app_secrets",
            sa.Column("name", sa.String(40), primary_key=True),
            sa.Column("value_ct", sa.LargeBinary(), nullable=False),
            sa.Column("key_version", sa.SmallInteger(), nullable=False),
        )
    for name in SIZES:
        if name not in _preference_columns():
            op.add_column("user_preferences", sa.Column(name, sa.String(8), nullable=True))
    if connection.dialect.name != "sqlite":
        row_security.enable_row_level_security(connection)


def downgrade() -> None:
    for name in SIZES:
        if name in _preference_columns():
            op.drop_column("user_preferences", name)
    for name in ("app_secrets", "security_events"):
        if name in _tables():
            op.drop_table(name)
