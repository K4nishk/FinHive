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
approved and reverted + 6 calendar months. A calendar month clamps to the month's end, and is
counted on India's calendar (IST, UTC+05:30, no daylight saving), as the app counts it. The rule
is written out here and not imported, so this step means the same thing whatever the app code
says later.

One new table, `agent_decision_tally` (outcome, reports): how many decided AGENT reports were
deleted, per outcome, so the agent's all-time approval rate survives the purge (fix cycle, N2).
It starts empty: nothing has been deleted before this step.

Neither column is a name, a group or an amount, so neither is encrypted; the table holds counts.
Idempotent like 0003 to 0010: a ledger that `create_all` already gave a column or the index is
left alone, a report that already has an expiry keeps it, the tally is made only if missing, and a
ledger with no `reports` table yet is skipped. Every column is added in place, so no encrypted
byte is touched, and the downgrade drops them (and the tally) in place.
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
TALLY = "agent_decision_tally"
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


IST = timezone(timedelta(hours=5, minutes=30), "IST")


def upgrade_time() -> datetime:
    """The moment of the upgrade, timezone-aware UTC."""
    return datetime.now(timezone.utc)


def expiry_from(now: datetime, life: relativedelta | timedelta) -> datetime:
    """`now` + `life` on India's calendar, as the column keeps it: UTC without the zone."""
    return (now.astimezone(IST) + life).astimezone(timezone.utc).replace(tzinfo=None)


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
    if TALLY not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            TALLY,
            sa.Column("outcome", sa.String(16), primary_key=True),
            sa.Column("reports", sa.Integer(), nullable=False),
        )

    # Every report with no expiry yet: counted from now, by its status. One UPDATE per status,
    # through SQLAlchemy Core (parameterised), touching only `expires_at`.
    now = upgrade_time()
    reports = sa.table(TABLE, sa.column("status", sa.String), sa.column("expires_at", sa.DateTime))
    for status, life in LIFE.items():
        op.execute(
            reports.update()
            .where(reports.c.status == status, reports.c.expires_at.is_(None))
            .values(expires_at=expiry_from(now, life))
        )


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if TALLY in tables:
        op.drop_table(TALLY)
    if TABLE not in tables:
        return
    # The index first: SQLite refuses to drop a column that an index uses.
    if EXPIRES_INDEX in _indexes():
        op.drop_index(EXPIRES_INDEX, table_name=TABLE)
    present = _present()
    for name, _ in NEW_COLUMNS:
        if name in present:
            # In place (SQLite 3.35+), not a batch rebuild: no encrypted row is touched.
            op.drop_column(TABLE, name)
