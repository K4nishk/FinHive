"""Which list a report is about: `reports.list_name` (Deposits reports, Q211).

Every report made before is about the securities, so the column starts as `securities`. Added in
place: no row is read, copied or decrypted. The downgrade refuses while a deposits report exists:
the older version would read its rows as securities.
"""

import sqlalchemy as sa
from alembic import op

revision = "0019_report_list"
down_revision = "0018_securities"
branch_labels = None
depends_on = None

TABLE, COLUMN = "reports", "list_name"


def _columns() -> set[str] | None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return None
    return {c["name"] for c in inspector.get_columns(TABLE)}


def upgrade() -> None:
    columns = _columns()
    if columns is not None and COLUMN not in columns:
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.String(10), nullable=False, server_default="securities"),
        )


def downgrade() -> None:
    columns = _columns()
    if columns is None or COLUMN not in columns:
        return
    reports = sa.table(TABLE, sa.column(COLUMN, sa.String))
    of_deposits = sa.select(sa.func.count()).select_from(reports).where(
        reports.c[COLUMN] == "deposits"
    )
    if op.get_bind().execute(of_deposits).scalar():
        raise RuntimeError(
            "the ledger holds deposits reports, and the older version would read them as "
            "securities reports; delete them first"
        )
    op.drop_column(TABLE, COLUMN)
