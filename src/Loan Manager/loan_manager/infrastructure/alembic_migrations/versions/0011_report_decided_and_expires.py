"""when a report was decided, and when it deletes itself (wave 4, lane DEL; decisions Q121, Q122).

Revision ID: 0011_report_decided_and_expires
Revises: 0010_report_record_originals

Two nullable columns on `reports`, both UTC without the zone (the repository adds it back):

- `decided_at`: when the report was approved, rejected or reverted. No earlier column records
  it, so every report that exists at the upgrade keeps NULL here.
- `expires_at`: when the report deletes itself, with the index `ix_reports_expires_at` (the
  expiry purge reads by it).

The upgrade gives every report that has no expiry yet one counted FROM THE UPGRADE TIME, because
no decision time is known (Q122): pending + 3 calendar months, rejected (`Declined`) + 7 days,
approved and reverted + 6 calendar months. A calendar month clamps to the month's end. The rule
is written out here and not imported, so this step means the same thing whatever the app code
says later.

Neither column is a name, a group or an amount, so neither is encrypted. Idempotent like 0003 to
0010: a ledger that `create_all` already gave a column or the index is left alone, a report that
already has an expiry keeps it, and a table that is not there yet is skipped. Every column is
added in place, so no encrypted byte is touched, and the downgrade drops them in place.
"""

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op
from dateutil.relativedelta import relativedelta

revision = "0011_report_decided_and_expires"
down_revision = "0010_report_record_originals"
branch_labels = None
depends_on = None

TABLE = "reports"
EXPIRES_INDEX = "ix_reports_expires_at"
NEW_COLUMNS: list[tuple[str, sa.types.TypeEngine]] = [
    ("decided_at", sa.DateTime()),
    ("expires_at", sa.DateTime()),
]
# The stored status word -> how long a report in it lives, from the upgrade (Q121, Q122).
LIFE = {
    "Pending": relativedelta(months=3),
    "Declined": timedelta(days=7),
    "Approved": relativedelta(months=6),
    "Reverted": relativedelta(months=6),
}


def upgrade_time() -> datetime:
    """The moment of the upgrade, in UTC without the zone (as the column keeps it)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _present() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _indexes() -> set[str]:
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    present = _present()
    for name, column_type in NEW_COLUMNS:
        if name not in present:
            op.add_column(TABLE, sa.Column(name, column_type, nullable=True))
    if EXPIRES_INDEX not in _indexes():
        op.create_index(EXPIRES_INDEX, TABLE, ["expires_at"])

    # Every report with no expiry yet: counted from now, by its status. One UPDATE per status,
    # through SQLAlchemy Core (parameterised), touching only `expires_at`.
    now = upgrade_time()
    reports = sa.table(TABLE, sa.column("status", sa.String), sa.column("expires_at", sa.DateTime))
    for status, life in LIFE.items():
        op.execute(
            reports.update()
            .where(reports.c.status == status, reports.c.expires_at.is_(None))
            .values(expires_at=now + life)
        )


def downgrade() -> None:
    if TABLE not in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    # The index first: SQLite refuses to drop a column that an index uses.
    if EXPIRES_INDEX in _indexes():
        op.drop_index(EXPIRES_INDEX, table_name=TABLE)
    present = _present()
    for name, _ in NEW_COLUMNS:
        if name in present:
            # In place (SQLite 3.35+), not a batch rebuild: no encrypted row is touched.
            op.drop_column(TABLE, name)
