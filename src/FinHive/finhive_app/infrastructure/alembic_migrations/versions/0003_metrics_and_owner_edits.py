"""metrics tables and reports.owner_edited (ARB D-19 items 20 and 21).

Revision ID: 0003_metrics_and_owner_edits
Revises: 0002_refresh_tokens

Why Alembic and not a hand-run script like `add_report_proposal_columns`: that
one rebuilds a table, which is why it is never run silently. This one only adds
a nullable column and two new tables, so it is safe to run at every start, it
is idempotent (each step checks first, so a ledger that `create_all` already
gave the tables or the column is left alone), and Alembic gives a downgrade for
free. The column is added in place and never rebuilt, so no encrypted byte is
touched.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_metrics_and_owner_edits"
down_revision = "0002_refresh_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    # `reports` may be absent on a brand-new ledger that Alembic ran against
    # before create_all (it is then created with the column by the model).
    if "reports" in tables and "owner_edited" not in {
        c["name"] for c in inspector.get_columns("reports")
    }:
        op.add_column("reports", sa.Column("owner_edited", sa.Boolean(), nullable=True))

    if "metrics_events" not in tables:
        op.create_table(
            "metrics_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("at", sa.DateTime(), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("duration_ms", sa.Integer(), nullable=False),
            sa.Column("outcome", sa.String(32), nullable=False),
            sa.Column("error_type", sa.String(80), nullable=True),
            sa.Column("steps", sa.Integer(), nullable=True),
            sa.Column("prompt_tokens", sa.Integer(), nullable=True),
            sa.Column("completion_tokens", sa.Integer(), nullable=True),
            sa.Column("model_calls", sa.Integer(), nullable=True),
            sa.Column("cost_usd", sa.String(24), nullable=True),
            sa.Column("unpriced_calls", sa.Integer(), nullable=True),
        )

    # Its own step: a metrics_events table made without the index still gets it.
    fresh = sa.inspect(op.get_bind())
    if "metrics_events" in set(fresh.get_table_names()) and "ix_metrics_events_at" not in {
        i["name"] for i in fresh.get_indexes("metrics_events")
    }:
        op.create_index("ix_metrics_events_at", "metrics_events", ["at"])

    if "metrics_daily" not in tables:
        op.create_table(
            "metrics_daily",
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("outcome", sa.String(32), nullable=False),
            sa.Column("calls", sa.Integer(), nullable=False),
            sa.Column("total_ms", sa.Integer(), nullable=False),
            sa.Column("max_ms", sa.Integer(), nullable=False),
            sa.Column("steps", sa.Integer(), nullable=False),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False),
            sa.Column("completion_tokens", sa.Integer(), nullable=False),
            sa.Column("cost_usd", sa.String(24), nullable=False),
            sa.PrimaryKeyConstraint("day", "kind", "name", "outcome"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "metrics_daily" in tables:
        op.drop_table("metrics_daily")
    if "metrics_events" in tables:
        op.drop_table("metrics_events")
    if "reports" in tables and "owner_edited" in {
        c["name"] for c in inspector.get_columns("reports")
    }:
        # SQLite 3.35+ can DROP COLUMN in place; batch mode would rebuild the
        # table (and so touch encrypted rows), which this migration must not do.
        op.drop_column("reports", "owner_edited")
