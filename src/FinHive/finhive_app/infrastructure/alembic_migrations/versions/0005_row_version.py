"""row_version on loans, reports and report_records (KCH-121, decision Q43; wave 3, lane W0).

Revision ID: 0005_row_version
Revises: 0004_spend_ledger_and_unpriced_flag

An integer that every write raises by 1. The API's ETag is `"v<n>"`, so a client that read
version 3 and writes after someone else made it 4 is refused with 409 instead of silently
overwriting. NOT NULL with a default of 1, so every existing row starts at 1 and nothing is
rewritten: the column is added in place (no table rebuild), so no encrypted byte is touched.

Idempotent like 0003 and 0004: a ledger that `create_all` already gave the column is left
alone, and a table that is not there yet (a brand-new ledger Alembic ran against before
create_all) is skipped, because the model then creates it with the column.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_row_version"
down_revision = "0004_spend_ledger_and_unpriced_flag"
branch_labels = None
depends_on = None

TABLES = ("loans", "reports", "report_records")


def _has_column(inspector: sa.Inspector, table: str) -> bool:
    return "row_version" in {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in TABLES:
        if table in tables and not _has_column(inspector, table):
            op.add_column(
                table,
                sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
            )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in TABLES:
        if table in tables and _has_column(inspector, table):
            # SQLite 3.35+ drops a column in place; batch mode would rebuild the table and
            # so touch encrypted rows, which this migration must not do.
            op.drop_column(table, "row_version")
