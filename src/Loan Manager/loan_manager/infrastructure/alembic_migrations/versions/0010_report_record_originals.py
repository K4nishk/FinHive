"""what a report row said before its first change (wave 4, lane W-M; decisions Q70, Q87).

Revision ID: 0010_report_record_originals
Revises: 0009_who_asked_modified_decided

Three nullable columns on `report_records`, for "3 months -> 10 days" on a modified row:

- `original_period` (integer), `original_unit` (`months` or `days`), `original_tds` (boolean).

They are set once, on a row's first change of period, unit or TDS, and never again. A row that
was never changed keeps NULL in all three (every row written before this migration, too). None
is encrypted: like `extension_period` itself they are a term, a unit and a flag, and none of them
is an amount, so they let nobody solve for a principal (CLAUDE.md derivation check).

Idempotent like 0003 to 0009: a ledger that `create_all` already gave a column is left alone, and
a table that is not there yet is skipped. Every column is added in place, so no encrypted byte of
`report_records` is touched, and the downgrade drops them in place.
"""

import sqlalchemy as sa
from alembic import op

revision = "0010_report_record_originals"
down_revision = "0009_who_asked_modified_decided"
branch_labels = None
depends_on = None

TABLE = "report_records"
NEW_COLUMNS: list[tuple[str, sa.types.TypeEngine]] = [
    ("original_period", sa.Integer()),
    ("original_unit", sa.String(10)),
    ("original_tds", sa.Boolean()),
]


def _present() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    present = _present()
    for name, column_type in NEW_COLUMNS:
        if name not in present:
            op.add_column(TABLE, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    present = _present()
    for name, _ in NEW_COLUMNS:
        if name in present:
            # In place (SQLite 3.35+), not a batch rebuild: no encrypted row is touched.
            op.drop_column(TABLE, name)
