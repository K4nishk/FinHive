"""who asked, who modified, who decided (wave 4, lane W4-0; decisions Q84, Q87).

Revision ID: 0009_who_asked_modified_decided
Revises: 0008_user_preferences

Three nullable columns that later wave 4 lanes fill. Every one holds a principal's USER ID, never
a name or an email, so none is encrypted:

- `agent_turns.asked_by` (with `ix_agent_turns_asked_by_created_at` on `(asked_by, created_at)`,
  for a per-user list of turns). The turn recorder writes it on every new turn. The same id also
  stays inside the encrypted trace blob for now: W-AG moves the AF4 owner check onto the column.
  Turns written before this stay NULL (accepted).
- `reports.modified_by` and `reports.modified_at`: set by W-M on a Modify save.
- `reports.decided_by`: who approved or declined the report. No earlier column records it (the
  tables hold `actor`, which is FORM or AGENT, and `owner_edited`, which is not a person).

D-19 item 21 (did the owner change any line before approval) needs no column: `reports.owner_edited`
(Alembic 0003) already records it.

Idempotent like 0003 to 0008: a ledger that `create_all` already gave a column or the index is
left alone, and a table that is not there yet is skipped. Every column is added in place, so no
encrypted byte is touched.
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_who_asked_modified_decided"
down_revision = "0008_user_preferences"
branch_labels = None
depends_on = None

ASKED_BY_INDEX = "ix_agent_turns_asked_by_created_at"

# table -> [(column name, column type)]
NEW_COLUMNS: dict[str, list[tuple[str, sa.types.TypeEngine]]] = {
    "agent_turns": [("asked_by", sa.String(64))],
    "reports": [
        ("modified_by", sa.String(64)),
        ("modified_at", sa.DateTime()),
        ("decided_by", sa.String(64)),
    ],
}


def _columns(inspector: sa.Inspector, table: str) -> set[str]:
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table, columns in NEW_COLUMNS.items():
        if table not in tables:
            continue
        present = _columns(inspector, table)
        for name, column_type in columns:
            if name not in present:
                op.add_column(table, sa.Column(name, column_type, nullable=True))

    fresh = sa.inspect(op.get_bind())
    if "agent_turns" in set(fresh.get_table_names()) and ASKED_BY_INDEX not in {
        i["name"] for i in fresh.get_indexes("agent_turns")
    }:
        op.create_index(ASKED_BY_INDEX, "agent_turns", ["asked_by", "created_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    # The index first: SQLite refuses to drop a column that an index uses.
    if "agent_turns" in tables and ASKED_BY_INDEX in {
        i["name"] for i in inspector.get_indexes("agent_turns")
    }:
        op.drop_index(ASKED_BY_INDEX, table_name="agent_turns")
    for table, columns in NEW_COLUMNS.items():
        if table not in tables:
            continue
        present = _columns(sa.inspect(op.get_bind()), table)
        for name, _ in columns:
            if name in present:
                # In place (SQLite 3.35+), not a batch rebuild: no encrypted row is touched.
                op.drop_column(table, name)
