"""Alembic environment. The caller hands in a live connection (no URL, no ini)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context

from loan_manager.infrastructure.database.schema import ensure_schema

connection = context.config.attributes["connection"]

# Revision ids here run past 32 characters (`0004_spend_ledger_and_unpriced_flag`), the default
# width for `alembic_version.version_num`. SQLite ignores a VARCHAR length; Postgres refuses the
# value (lane PG). On a server database the table is made wide enough first; Alembic then uses it.
# SQLite ledgers keep the table Alembic has always made.
if connection.dialect.name != "sqlite":
    # T8 (H-Q33): the version table lives in schema `finhive` too (the connection's search_path).
    ensure_schema(connection)
    sa.Table(
        "alembic_version",
        sa.MetaData(),
        sa.Column("version_num", sa.String(128), nullable=False),
        sa.PrimaryKeyConstraint("version_num", name="alembic_version_pkc"),
    ).create(connection, checkfirst=True)

context.configure(connection=connection, target_metadata=None)
with context.begin_transaction():
    context.run_migrations()
