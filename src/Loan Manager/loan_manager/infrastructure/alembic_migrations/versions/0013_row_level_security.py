"""row-level security on every FinHive table (T8, H-Q33; hosting lane H-FIX2).

Revision ID: 0013_row_level_security
Revises: 0012_report_record_original_rates

Postgres only: turns `ENABLE ROW LEVEL SECURITY` on for every table of schema `finhive`, the
version table included, with no policy. A role that is neither the owner nor a superuser (the
Supabase Data API's `anon` and `authenticated`) then sees no row and writes none. The app
connects as the table owner, whom RLS does not restrict, and no table is `FORCE`d: so the app
behaves as before.

A table a later revision adds must call `row_security.enable_row_level_security(op.get_bind())`
itself; `python -m loan_manager.tools.check_rls` fails while one has it off. SQLite has no RLS:
this revision does nothing there.

The downgrade turns RLS off again on every table of the schema; the schema stays.
"""

from alembic import op

from loan_manager.infrastructure.database import row_security

revision = "0013_row_level_security"
down_revision = "0012_report_record_original_rates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    row_security.enable_row_level_security(connection)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        return
    row_security.disable_row_level_security(connection)
