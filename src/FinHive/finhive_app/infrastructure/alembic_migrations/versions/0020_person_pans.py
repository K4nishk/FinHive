"""PANs: `person_pans` and `pan_events` (wave 5, Q215 to Q217 and Q221).

Idempotent like 0017: a ledger that `create_all` already gave the tables is left as it is. On
Postgres both get row-level security. The downgrade drops both, and refuses while a PAN is held.
A person's number is not used twice (`sqlite_autoincrement`), so an old event never points at
somebody else.
"""

import sqlalchemy as sa
from alembic import op

from finhive_app.infrastructure.database import row_security

revision = "0020_person_pans"
down_revision = "0019_report_list"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    tables = set(sa.inspect(connection).get_table_names())
    if "person_pans" not in tables:
        op.create_table(
            "person_pans",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name_ct", sa.LargeBinary(), nullable=False),
            sa.Column("pan_ct", sa.LargeBinary(), nullable=False),
            sa.Column("key_version", sa.SmallInteger(), nullable=False),
            sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
            sqlite_autoincrement=True,
        )
    if "pan_events" not in tables:
        op.create_table(
            "pan_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("at", sa.DateTime(), nullable=False),
            sa.Column("person_id", sa.Integer(), nullable=False),
            sa.Column("action", sa.String(10), nullable=False),
            sa.Column("user_id", sa.String(64), nullable=False),
        )
    if connection.dialect.name != "sqlite":
        row_security.enable_row_level_security(connection)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    held = sa.select(sa.func.count()).select_from(sa.table("person_pans"))
    if "person_pans" in tables and bind.execute(held).scalar():
        raise RuntimeError(
            "the ledger holds PANs, and this downgrade would delete them; remove them first"
        )
    for name in ("person_pans", "pan_events"):
        if name in tables:
            op.drop_table(name)
