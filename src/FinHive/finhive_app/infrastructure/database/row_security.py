"""Row-level security on every FinHive table (T8, H-Q33; the second wall after schema `finhive`).

`ALTER TABLE ... ENABLE ROW LEVEL SECURITY` with no policy denies every row to any role that is
neither the table's owner nor a superuser (and neither bypasses RLS). The app connects as the
table owner, and Postgres does not restrict an owner unless the table is also `FORCE`d, which is
NOT done here: so the app reads and writes as before while the Supabase `anon` and
`authenticated` roles, which the Data API uses, see nothing and write nothing. Backups and
migrations run as the owner too.

`tables_without_rls` is the check: any table in schema `finhive` with RLS off is a finding.
SQLite has no RLS: every function here returns an empty list for it.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from finhive_app.infrastructure.database.schema import FINHIVE_SCHEMA

# `relkind` r = ordinary table, p = partitioned table.
_TABLES = text(
    "SELECT c.relname, c.relrowsecurity FROM pg_class c"
    " JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = :schema AND c.relkind IN ('r', 'p') ORDER BY c.relname"
)


# What opens a table although its RLS is on. FinHive makes none of these: a policy (one made in
# the Supabase dashboard lets a Data API role in), and a view, a materialized view or a foreign
# table, which RLS does not cover (a view reads as its owner).
_POLICIES = text(
    "SELECT DISTINCT tablename FROM pg_policies WHERE schemaname = :schema ORDER BY tablename"
)
_VIEWS = text(
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = :schema AND c.relkind IN ('v', 'm', 'f') ORDER BY c.relname"
)


def _rows(bind: Engine | Connection) -> list[tuple[str, bool]]:
    if bind.dialect.name == "sqlite":
        return []
    if isinstance(bind, Engine):
        with bind.connect() as connection:
            result = connection.execute(_TABLES, {"schema": FINHIVE_SCHEMA}).all()
    else:
        result = bind.execute(_TABLES, {"schema": FINHIVE_SCHEMA}).all()
    return [(name, bool(on)) for name, on in result]


def finhive_tables(bind: Engine | Connection) -> list[str]:
    """Every table in schema `finhive` (the version table included)."""
    return [name for name, _ in _rows(bind)]


def tables_without_rls(bind: Engine | Connection) -> list[str]:
    """The tables in schema `finhive` whose row-level security is off, by name."""
    return [name for name, on in _rows(bind) if not on]


def policies_and_views(engine: Engine) -> tuple[list[str], list[str]]:
    """The tables of schema `finhive` that have a policy, and its views, by name."""
    if engine.dialect.name == "sqlite":
        return [], []
    with engine.connect() as connection:
        policies = connection.execute(_POLICIES, {"schema": FINHIVE_SCHEMA}).scalars().all()
        views = connection.execute(_VIEWS, {"schema": FINHIVE_SCHEMA}).scalars().all()
    return list(policies), list(views)


def enable_row_level_security(connection: Connection) -> list[str]:
    """Turn RLS on for every table of schema `finhive` that has it off; return their names.
    Idempotent. For a migration's own connection."""
    quote = connection.dialect.identifier_preparer.quote
    turned_on = tables_without_rls(connection)
    for name in turned_on:
        connection.execute(
            text(f"ALTER TABLE {quote(FINHIVE_SCHEMA)}.{quote(name)} ENABLE ROW LEVEL SECURITY")
        )
    return turned_on


def disable_row_level_security(connection: Connection) -> None:
    """The downgrade: RLS off for every table of schema `finhive`."""
    quote = connection.dialect.identifier_preparer.quote
    for name in finhive_tables(connection):
        connection.execute(
            text(f"ALTER TABLE {quote(FINHIVE_SCHEMA)}.{quote(name)} DISABLE ROW LEVEL SECURITY")
        )
