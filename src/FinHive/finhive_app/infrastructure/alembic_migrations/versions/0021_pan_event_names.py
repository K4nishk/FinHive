"""The name on a PAN record (Q227): `name_ct` and `key_version` on `pan_events`.

The record must still say whose PAN it was after the PAN is removed. Both columns are nullable:
a record written before this step has no name, and reading it falls back to the holder of the
PAN. Idempotent like 0019. The downgrade drops both columns, and with them the stored names.
"""

import sqlalchemy as sa
from alembic import op

revision = "0021_pan_event_names"
down_revision = "0020_person_pans"
branch_labels = None
depends_on = None

TABLE = "pan_events"


def _columns() -> set[str]:
    found = sa.inspect(op.get_bind())
    if TABLE not in found.get_table_names():
        return set()
    return {c["name"] for c in found.get_columns(TABLE)}


def upgrade() -> None:
    columns = _columns()
    if "name_ct" not in columns:
        op.add_column(TABLE, sa.Column("name_ct", sa.LargeBinary(), nullable=True))
    if "key_version" not in columns:
        op.add_column(TABLE, sa.Column("key_version", sa.SmallInteger(), nullable=True))


def downgrade() -> None:
    columns = _columns()
    for name in ("key_version", "name_ct"):
        if name in columns:
            op.drop_column(TABLE, name)
