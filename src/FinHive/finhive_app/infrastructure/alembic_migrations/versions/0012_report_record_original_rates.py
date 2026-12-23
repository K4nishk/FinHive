"""the rate pair a report row was made with (wave 4 stack step; decisions Q131, Q70, Q113).

Revision ID: 0012_report_record_original_rates
Revises: 0011_report_decided_and_expires

Two nullable columns on `report_records`, so a rate change in Modify shows old -> new as Period
does (Q70):

- `original_interest_rate`, `original_commission_rate` (`NUMERIC(5, 2)`, as the rates themselves).

A row gets them when it is written (the same pair as its rates) and they never change after:
Modify (Q113) moves `interest_rate` and `commission_rate`, never these. Every row that exists at
the upgrade gets original = current, because no earlier split was ever stored (Q131). Neither is
encrypted: like `interest_rate` and `commission_rate` they are percentages, not amounts, so they
let nobody solve for a principal (CLAUDE.md derivation check).

Idempotent like 0003 to 0011: a ledger that `create_all` already gave a column is left alone, a
row whose original is already set keeps it, and a ledger with no `report_records` table yet is
skipped. Every column is added in place, so no encrypted byte of `report_records` is touched, and
the downgrade drops them in place.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012_report_record_original_rates"
down_revision = "0011_report_decided_and_expires"
branch_labels = None
depends_on = None

TABLE = "report_records"
# (new column, the current column it starts as)
NEW_COLUMNS: list[tuple[str, str]] = [
    ("original_interest_rate", "interest_rate"),
    ("original_commission_rate", "commission_rate"),
]


def _present() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    present = _present()
    for name, _ in NEW_COLUMNS:
        if name not in present:
            op.add_column(TABLE, sa.Column(name, sa.Numeric(5, 2), nullable=True))

    # Every row with no original yet: the pair it holds now. One UPDATE per column, through
    # SQLAlchemy Core (parameterised), touching only the new column.
    records = sa.table(
        TABLE,
        *(sa.column(name, sa.Numeric(5, 2)) for pair in NEW_COLUMNS for name in pair),
    )
    for name, current in NEW_COLUMNS:
        op.execute(
            records.update()
            .where(records.c[name].is_(None))
            .values({name: records.c[current]})
        )


def downgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    present = _present()
    for name, _ in NEW_COLUMNS:
        if name in present:
            # In place (SQLite 3.35+), not a batch rebuild: no encrypted row is touched.
            op.drop_column(TABLE, name)
