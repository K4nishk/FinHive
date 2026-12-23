"""FinHive's own Postgres schema (T8, H-Q33).

Supabase publishes every table of the `public` schema through its Data API, with the public anon
key. FinHive therefore keeps every table, the Alembic version table included, in a schema of its
own, `finhive`, that the Data API does not expose. Every Postgres connection pins `search_path` to
that schema alone, so an unqualified table name means a `finhive` table and `public` is never read
or written. The name is fixed: it is not a setting.

SQLite has no schemas: nothing here touches it.
"""

from __future__ import annotations

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.schema import CreateSchema

FINHIVE_SCHEMA = "finhive"


def pin_search_path(dbapi_connection, _connection_record) -> None:
    """`connect` listener for a Postgres engine: `SET search_path TO finhive` on the driver's own
    connection, outside any transaction, so a later rollback cannot undo it.

    A session pooler keeps the connection for the client's whole session, so the setting holds.
    The schema may not exist yet: `ensure_schema` makes it. Until then a `CREATE TABLE` without a
    schema fails, which is wanted: it never falls back to `public`.
    """
    previous = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    try:
        dbapi_connection.execute(f"SET search_path TO {FINHIVE_SCHEMA}")
    finally:
        dbapi_connection.autocommit = previous


def ensure_schema(bind: Engine | Connection) -> None:
    """Create schema `finhive` on a Postgres database if it is missing; SQLite: nothing.

    Call it where tables are first built (start-up, under the upgrade lock) and from the Alembic
    environment, before the version table is made.
    """
    if bind.dialect.name == "sqlite":
        return
    if isinstance(bind, Engine):
        with bind.begin() as connection:
            connection.execute(CreateSchema(FINHIVE_SCHEMA, if_not_exists=True))
    else:
        bind.execute(CreateSchema(FINHIVE_SCHEMA, if_not_exists=True))


# Q207: old table name -> new. Alembic 0018 renames them, after the pre-upgrade backup.
RENAMED_TABLES = {
    "loans": "securities",
    "loan_meta": "security_meta",
    "loan_history": "security_history",
}


def ledger_table_names() -> set[str]:
    """Every table name a FinHive ledger has or, before the rename (Q207), had."""
    import loan_manager.infrastructure.auth.models  # noqa: F401 - registers its tables
    from loan_manager.infrastructure.database.models import Base

    return {t.name for t in Base.metadata.sorted_tables} | {*RENAMED_TABLES, "alembic_version"}


class LedgerInPublicSchemaError(RuntimeError):
    """The database holds FinHive tables in schema `public` (C2 review S4). The message is fixed
    apart from table names: no URL, no row."""


def refuse_ledger_in_public(bind: Engine) -> None:
    """Postgres only: raise `LedgerInPublicSchemaError` when `public` holds a FinHive table.
    Lane PG's first layout kept the ledger there; starting beside it would make a new, empty
    ledger in `finhive` and serve no securities while the old rows stay in the Data API's schema."""
    if bind.dialect.name == "sqlite":
        return
    from sqlalchemy import inspect

    found = sorted(ledger_table_names() & set(inspect(bind).get_table_names(schema="public")))
    if found:
        raise LedgerInPublicSchemaError(
            f"the database holds FinHive tables in schema public ({', '.join(found)}): move each "
            f"with ALTER TABLE public.<table> SET SCHEMA {FINHIVE_SCHEMA}, or drop them if they "
            "are not wanted, then start again"
        )
