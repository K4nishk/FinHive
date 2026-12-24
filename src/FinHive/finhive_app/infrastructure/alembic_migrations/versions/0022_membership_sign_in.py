"""Two sign-in rules on a membership (Q230), for sign-in at an outside service.

`must_change_password`: a password someone else gave, to be changed before anything else.
`signed_in_after` (Unix seconds): an access token issued before it is refused. Idempotent like
0021. The downgrade drops both columns: a person who had to change a password no longer has to.
"""

import sqlalchemy as sa
from alembic import op

revision = "0022_membership_sign_in"
down_revision = "0021_pan_event_names"
branch_labels = None
depends_on = None

TABLE = "memberships"


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    columns = _columns()
    if "must_change_password" not in columns:
        op.add_column(
            TABLE,
            sa.Column(
                "must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )
    if "signed_in_after" not in columns:
        op.add_column(TABLE, sa.Column("signed_in_after", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    columns = _columns()
    for name in ("signed_in_after", "must_change_password"):
        if name in columns:
            op.drop_column(TABLE, name)
