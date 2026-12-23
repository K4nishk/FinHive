"""the Deposits list: `deposits` and `deposit_meta` (wave 5, lane DEPOSITS, Q209).

Revision ID: 0017_deposits
Revises: 0016_ask_usage

`deposits` has the columns of `loans`: the four names and the amount as AES-256-GCM `_ct`, a
blind index beside each name (never beside the amount), `key_version` and `row_version`. It is a
table of its own, not a "kind" column on `loans`, so that no report, Ask tool or export of the
loans can include a deposit. `deposit_meta` is its reference id counter.

Idempotent like 0008: a ledger that `create_all` already gave the tables is left as it is. On
Postgres both get row-level security, as every table of the schema does (0013). The downgrade
drops both, and refuses while `deposits` holds a row: the deposits would be lost. Dropping the
counter also means a later upgrade can issue an id again that a deleted deposit had, so a person
who downgrades an emptied list must expect ids to be used a second time.
"""

import sqlalchemy as sa
from alembic import op

from loan_manager.infrastructure.database import row_security

revision = "0017_deposits"
down_revision = "0016_ask_usage"
branch_labels = None
depends_on = None

NAMES = ("borrower_name", "borrower_group", "depositor_name", "depositor_group")


def upgrade() -> None:
    connection = op.get_bind()
    tables = set(sa.inspect(connection).get_table_names())
    if "deposits" not in tables:
        op.create_table(
            "deposits",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("reference_id", sa.String(20), nullable=False),
            *(
                sa.Column(f"{name}_ct", sa.LargeBinary(), nullable=name == "depositor_group")
                for name in NAMES
            ),
            *(
                sa.Column(f"{name}_bidx", sa.LargeBinary(), nullable=name == "depositor_group")
                for name in NAMES
            ),
            sa.Column("amount_ct", sa.LargeBinary(), nullable=False),
            sa.Column("giving_date", sa.Date(), nullable=False),
            sa.Column("due_period", sa.Integer(), nullable=True),
            sa.Column("due_date", sa.Date(), nullable=True),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("key_version", sa.SmallInteger(), nullable=False),
            sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        )
        op.create_index("ix_deposits_reference_id", "deposits", ["reference_id"], unique=True)
        for column in (*(f"{name}_bidx" for name in NAMES), "status"):
            op.create_index(f"ix_deposits_{column}", "deposits", [column])
    if "deposit_meta" not in tables:
        op.create_table(
            "deposit_meta",
            sa.Column("year_month", sa.String(7), primary_key=True),
            sa.Column("last_order", sa.Integer(), nullable=False),
        )
    if connection.dialect.name != "sqlite":
        row_security.enable_row_level_security(connection)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "deposits" in tables:
        deposits = sa.table("deposits")
        if bind.execute(sa.select(sa.func.count()).select_from(deposits)).scalar():
            raise RuntimeError(
                "the ledger holds deposits, and this downgrade would delete them; export and "
                "delete them first"
            )
    for name in ("deposits", "deposit_meta"):
        if name in tables:
            op.drop_table(name)
