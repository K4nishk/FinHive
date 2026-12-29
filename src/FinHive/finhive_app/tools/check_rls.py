"""The row-level security check (T8, H-Q33): fail if a FinHive table has RLS off, or is opened by a
policy or a view.

    python -m finhive_app.tools.check_rls

Reads the database from `FINHIVE_DATABASE_URL` (the same setting the service uses), looks at every
table in schema `finhive` and, as a second look, at `public`: a FinHive table there is a finding
too. Prints table names only, never a URL or a row. A schema with no table at all is a failure: a
check that passes on nothing proves nothing.

Exit codes: 0 every table has RLS on (or the ledger is SQLite, which has none), 1 a finding or no
table, 2 the database setting is missing or not readable.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Engine

from finhive_app import config
from finhive_app.infrastructure.database import row_security
from finhive_app.infrastructure.database.schema import FINHIVE_SCHEMA

# The tables the app itself makes: a table of this name in `public` is a FinHive table that
# landed where the Data API would publish it.
_IN_PUBLIC = text(
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') ORDER BY c.relname"
)


def findings(engine: Engine, finhive_names: set[str] | None = None) -> list[str]:
    """One sentence per finding; empty means the check passes."""
    if engine.dialect.name == "sqlite":
        return []
    names = row_security.finhive_tables(engine)
    off = set(row_security.tables_without_rls(engine))
    out = [f"{FINHIVE_SCHEMA}.{name}: row-level security is OFF" for name in names if name in off]
    policies, views = row_security.policies_and_views(engine)
    out += [
        f"{FINHIVE_SCHEMA}.{name}: has a row-level security policy (FinHive makes none)"
        for name in policies
    ]
    out += [
        f"{FINHIVE_SCHEMA}.{name}: a view, which row-level security does not cover"
        for name in views
    ]
    if not names:
        out.append(f"schema {FINHIVE_SCHEMA} holds no table (nothing was checked)")
    known = finhive_names if finhive_names is not None else _model_table_names()
    with engine.connect() as connection:
        in_public = {row[0] for row in connection.execute(_IN_PUBLIC)}
    out += [
        f"public.{name}: a FinHive table is in the public schema"
        for name in sorted(in_public & known)
    ]
    return out


def _model_table_names() -> set[str]:
    from finhive_app.infrastructure.database.schema import ledger_table_names

    return ledger_table_names()


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    from finhive_app.infrastructure.database.database_url import (
        DatabaseUrlError,
        create_database_engine,
        is_sqlite,
        resolve_database_url,
    )

    if config.database_url_setting(env) is None:
        print(f"{config.DATABASE_URL_ENV} is not set: nothing to check.", file=sys.stderr)
        return 2
    try:
        url = resolve_database_url(env)
    except DatabaseUrlError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if is_sqlite(url):
        print("SQLite has no row-level security: nothing to check.")
        return 0
    engine = create_database_engine(url)
    try:
        found = findings(engine)
    except Exception as exc:  # noqa: BLE001 - the driver's text can quote the URL
        print(f"could not read the database ({type(exc).__name__})", file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    if found:
        for line in found:
            print(f"FAIL {line}")
        return 1
    print(f"OK: every table in schema {FINHIVE_SCHEMA} has row-level security on.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
