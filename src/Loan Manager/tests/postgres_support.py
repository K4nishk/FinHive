"""Run the suites against a throwaway Postgres database (lane PG, slice 1).

Set `FINHIVE_TEST_POSTGRES_URL` to a Postgres server URL whose user may create databases, for
example `postgresql://postgres@/postgres?host=/tmp/claude/finhive-lanes/lane-pg-pgdata`. The
session then creates one database named `finhive_test_<pid>_<hex>`, points the `in_memory_engine`
fixture at it, and drops it at the end. Unset: every test runs on SQLite, as before.

Tests that are SQLite-only by nature carry `@pytest.mark.sqlite_only("why")`; in a Postgres run
they are skipped with that reason, never silently. Never point the URL at a ledger: the harness
creates and drops only a database whose name it made, and refuses any other name.
"""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

import psycopg
from loan_manager import config
from loan_manager.infrastructure.database.database_url import resolve_database_url
from psycopg import sql
from sqlalchemy.engine import URL, Engine

TEST_POSTGRES_ENV = "FINHIVE_TEST_POSTGRES_URL"
THROWAWAY_PREFIX = "finhive_test_"
_THROWAWAY = re.compile(rf"{THROWAWAY_PREFIX}\d+_[0-9a-f]{{8}}")
SQLITE_ONLY_MARK = "sqlite_only"


class NotAThrowawayDatabaseError(RuntimeError):
    """The harness was about to create or drop a database it did not name."""


def server_url_for_tests(env: Mapping[str, str] | None = None) -> URL | None:
    """The server URL from `FINHIVE_TEST_POSTGRES_URL` (same driver rules as the app's
    setting), or None when unset: the suites then run on SQLite."""
    env = os.environ if env is None else env
    raw = env.get(TEST_POSTGRES_ENV, "").strip()
    if not raw:
        return None
    return resolve_database_url({config.DATABASE_URL_ENV: raw})


def throwaway_name() -> str:
    return f"{THROWAWAY_PREFIX}{os.getpid()}_{secrets.token_hex(4)}"


def assert_throwaway(name: str | None) -> str:
    """`name` if the harness made it, else `NotAThrowawayDatabaseError`."""
    if not name or not _THROWAWAY.fullmatch(name):
        raise NotAThrowawayDatabaseError("refusing a database the test harness did not create")
    return name


def _admin_dsn(server: URL) -> str:
    return server.set(drivername="postgresql").render_as_string(hide_password=False)


def _run_admin(server: URL, statement: sql.Composed) -> None:
    with psycopg.connect(_admin_dsn(server), autocommit=True) as conn:
        conn.execute(statement)


@contextmanager
def throwaway_database(server: URL) -> Iterator[URL]:
    """Create a fresh database on `server`, yield its URL, then drop it (connections forced off)."""
    name = assert_throwaway(throwaway_name())
    _run_admin(server, sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield server.set(database=name)
    finally:
        _run_admin(
            server,
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(assert_throwaway(name))
            ),
        )


def sqlite_only_reason(marks: list, postgres_on: bool) -> str | None:
    """The skip reason for a test carrying `sqlite_only` in a Postgres run, else None."""
    if not postgres_on:
        return None
    for mark in marks:
        if mark.name == SQLITE_ONLY_MARK:
            why = mark.args[0] if mark.args else mark.kwargs.get("reason", "no reason given")
            return f"SQLite-only: {why}"
    return None


def reset_database(url: URL) -> None:
    """Empty the throwaway database for the next test: end its other sessions, then drop
    schema `finhive` and recreate `public`. Refuses any database the harness did not create."""
    name = assert_throwaway(url.database)
    with psycopg.connect(_admin_dsn(url), autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        conn.execute("DROP SCHEMA IF EXISTS finhive CASCADE")
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")


def ledger_rows(engine: Engine, tables: tuple[str, ...] | None = None) -> list[tuple]:
    """Every stored row of `tables` (default: every table), each table's rows sorted by all of
    their repr: equal before and after means nothing was written. Works on SQLite and on
    Postgres, through SQLAlchemy Core (table names come from the database's own schema)."""
    from sqlalchemy import MetaData, Table, inspect, select

    with engine.connect() as conn:
        names = tables if tables is not None else tuple(sorted(inspect(conn).get_table_names()))
        meta = MetaData()
        out = []
        for name in names:
            table = Table(name, meta, autoload_with=conn)
            rows = (tuple(row) for row in conn.execute(select(table)))
            out.append((name, tuple(sorted(rows, key=repr))))  # json has no SQL ordering
        return out
