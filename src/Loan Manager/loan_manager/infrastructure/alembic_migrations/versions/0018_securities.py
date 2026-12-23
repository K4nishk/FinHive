"""Loans are now called securities (decision Q207): rename the three tables, keep every row.

`loans` -> `securities`, `loan_meta` -> `security_meta`, `loan_history` -> `security_history`.
A rename in place: no row is read, copied or decrypted. The blind indexes and the ciphertext do
not depend on a table's name, so names still match and amounts still open.

`DatabaseSession.initialize` does not make the new tables while the old ones are there, so an old
ledger reaches this step with the old names only. A ledger that has both is refused when the new
table holds rows: which one is right is a person's decision. A new, empty one is dropped.
A brand-new ledger has the new names already, and nothing happens.
"""

import sqlalchemy as sa
from alembic import op

revision = "0018_securities"
down_revision = "0017_deposits"
branch_labels = None
depends_on = None

TABLES = (
    ("loans", "securities"),
    ("loan_meta", "security_meta"),
    ("loan_history", "security_history"),
)


def _rename(old: str, new: str) -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if old not in tables:
        return
    if new in tables:
        if bind.execute(sa.select(sa.func.count()).select_from(sa.table(new))).scalar():
            raise RuntimeError(
                f"the ledger holds both {old} and {new} with rows; restore the latest backup "
                "or ask for help before starting again"
            )
        op.drop_table(new)
    op.rename_table(old, new)
    # An index keeps its old name through a rename, and a name can be used once per database.
    for index in sa.inspect(bind).get_indexes(new):
        name = index["name"]
        if name and f"_{old}_" in name:
            op.drop_index(name, table_name=new)
            op.create_index(
                name.replace(f"_{old}_", f"_{new}_"),
                new,
                list(index["column_names"]),
                unique=bool(index["unique"]),
            )
    if bind.dialect.name == "postgresql":
        # Cosmetic, so that an old and a new database read the same.
        for kind, suffix in (("INDEX", "_pkey"), ("SEQUENCE", "_id_seq")):
            op.execute(f"ALTER {kind} IF EXISTS {old}{suffix} RENAME TO {new}{suffix}")


def upgrade() -> None:
    for old, new in TABLES:
        _rename(old, new)


def downgrade() -> None:
    for old, new in TABLES:
        _rename(new, old)
