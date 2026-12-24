from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import URL
from sqlalchemy.engine.base import Engine
from sqlalchemy.orm import Session, sessionmaker

from finhive_app.config import BACKUP_DIR, DATA_DIR, DB_PATH, EXPORT_DIR, LOG_DIR
from finhive_app.infrastructure.database.models import Base
from finhive_app.infrastructure.database.schema import (
    RENAMED_TABLES,
    ensure_schema,
    refuse_ledger_in_public,
)

# `spend_ledger` is not here since Alembic 0007 (Q38): it moved to `SpendBase`, so the ledger's
# metadata no longer holds it and `create_all` cannot make it.
# `agent_decision_tally` (Alembic 0011, lane DEL N2) likewise: two instances starting at once
# would otherwise race to create it on a ledger from before 0011, and one of them would hang.
ALEMBIC_ONLY_TABLES = frozenset({"metrics_events", "metrics_daily", "agent_decision_tally"})


def _set_sqlite_pragmas(dbapi_connection, connection_record) -> None:
    """`PRAGMA journal_mode=WAL` on every new DBAPI connection.

    docs/MVP1_1_ASK_FINHIVE.md §4 requires WAL: Ask FinHive (KCH-241) reads
    from a worker `QThread` on its own SQLite connection while the UI thread
    may be mid-write on another. SQLite's default (DELETE/rollback-journal)
    mode takes an exclusive lock for the whole write, which would stall the
    UI thread's own queries behind the agent's, and vice versa; WAL lets
    readers proceed against the last-committed snapshot concurrently with a
    writer. This is connection CONFIGURATION, not a data query -- ORCH
    ruling (KCH-231 plan) is that it belongs here, in the `connect` event
    listener, same as `check_same_thread` below.

    WAL keeps `<db>-wal`/`<db>-shm` sidecar files beside the main one and
    depends on POSIX shared-memory semantics between processes mapping them.
    It does NOT work correctly on a network filesystem or a folder synced by
    Dropbox/OneDrive/iCloud Drive/Google Drive -- writes are not guaranteed
    visible to another reader of the same file there. `data/` (and any
    `FINHIVE_DB_PATH` override) must stay on local disk.
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


def _begin_before_first_savepoint(connection, name) -> None:
    """Open the driver's transaction before a SAVEPOINT, if none is open yet.

    pysqlite only begins a transaction at the first INSERT, UPDATE or DELETE.
    A SAVEPOINT issued before that (the security repository uses one per insert,
    to retry a reference-id clash) starts a transaction itself, and RELEASE
    then COMMITS it: rows staged earlier in the unit of work would be saved,
    and a later rollback could not undo them. SQLAlchemy fires this event
    before it sends the SAVEPOINT.

    Only savepoints get an explicit BEGIN. Beginning EVERY transaction (the
    full pysqlite recipe) takes the read snapshot at a unit of work's first
    SELECT. In WAL, a later write then fails at once with `database is locked`
    if any other connection committed in between, such as the Ask FinHive
    worker saving a turn (Opus review, 2026-12-01).

    It is connection configuration, like the WAL pragma above, so it lives
    here and not in a repository. Nothing sets an `isolation_level` execution
    option today; one that does changes pysqlite's transaction handling, so
    re-check this hook against it.
    """
    if not connection.connection.dbapi_connection.in_transaction:
        connection.exec_driver_sql("BEGIN")


def is_lock_timeout(exc: BaseException) -> bool:
    """True for SQLite's "database is locked": another connection held the write lock for
    longer than the engine's busy timeout. Reads the DBAPI message only to classify it; the
    text is never shown or logged (it can carry bound values on other errors)."""
    orig = getattr(exc, "orig", exc)
    if getattr(orig, "sqlstate", None) == "55P03":  # Postgres: lock_not_available (lock_timeout)
        return True
    return "database is locked" in str(orig).lower()


# A session that needs the database's write lock for its whole transaction
# (the spend ledger, #85) asks for it with this execution option.
SQLITE_WRITE_LOCK = "finhive_sqlite_write_lock"


def _begin_immediate_when_asked(connection) -> None:
    """`BEGIN IMMEDIATE` for a connection that set `SQLITE_WRITE_LOCK`: the write
    lock is taken before the first read, so a check followed by a write cannot
    race another process. Every other transaction is left to pysqlite.

    A transaction that is already open cannot be upgraded to hold the lock from
    its start, so asking for the lock then is an error, not a silent unlocked
    run: the caller refuses."""
    if not connection.get_execution_options().get(SQLITE_WRITE_LOCK):
        return
    if connection.connection.dbapi_connection.in_transaction:
        raise RuntimeError("the write lock was asked for inside an open transaction")
    connection.exec_driver_sql("BEGIN IMMEDIATE")


def configure_sqlite_transactions(engine: Engine) -> Engine:
    """Make a rollback undo every insert of a unit of work on SQLite,
    savepoints included, and let a session ask for the write lock up front
    (`SQLITE_WRITE_LOCK`). Every SQLite engine that repositories write through
    must have it: the app's (below) and the tests'."""
    event.listen(engine, "savepoint", _begin_before_first_savepoint)
    event.listen(engine, "begin", _begin_immediate_when_asked)
    return engine


def create_copy_engine(copy: sqlite3.Connection) -> Engine:
    """An engine on one open SQLite connection, such as a copy of a ledger in memory."""
    from sqlalchemy.pool import StaticPool

    return create_engine(
        "sqlite://", creator=lambda: copy, poolclass=StaticPool, hide_parameters=True
    )


def create_sqlite_engine(db_path: Path) -> Engine:
    """One SQLite `Engine` bound to `db_path`, WAL-enabled via the `connect`
    listener above.

    `check_same_thread=False` is required for the same reason as WAL: a
    `QThread` worker and the UI thread each open their own `Session` (never
    share one connection unsynchronised), but SQLAlchemy's own connection
    pool is what actually recycles the underlying DBAPI connection, and its
    housekeeping can run off the thread that first created it.
    """
    engine = create_engine(
        URL.create("sqlite", database=str(db_path)),
        connect_args={"check_same_thread": False},
        echo=False,
        # An error's text must never carry the bound values: they hold names, amounts and a
        # person's free-text note (NPI). A failed write is then logged by its type only.
        hide_parameters=True,
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    return configure_sqlite_transactions(engine)


def tables_waiting_for_rename(engine: Engine) -> set[str]:
    """The new names whose old table is still in this ledger. `create_all` must not make them:
    an empty `securities` beside a full `loans` would look like a ledger that lost its rows."""
    present = set(inspect(engine).get_table_names())
    return {new for old, new in RENAMED_TABLES.items() if old in present}


def create_database_engine(url):
    """Indirection so a test can see which URL the session built its engine from."""
    from finhive_app.infrastructure.database.database_url import create_database_engine as make

    return make(url)


class DatabaseSession:
    _engine: Engine | None = None
    _SessionLocal = None

    @classmethod
    def initialize(cls, db_path: Path | None = None) -> None:
        """Wire the process-wide engine/session factory.

        `db_path` defaults to the module-level `DB_PATH` (itself
        `FINHIVE_DB_PATH` or `DEFAULT_DB_PATH`, see `config.py`) so existing
        callers (`main.py`) are unaffected; the demo seeder passes an
        explicit path instead of relying on the environment.
        """
        from finhive_app.infrastructure.database.database_url import (
            is_sqlite,
            resolve_database_url,
        )

        # No path given: `FINHIVE_DATABASE_URL` (lane PG) if set, else today's SQLite file.
        # An explicit path (the demo seeder, tests) is always that SQLite file.
        if db_path is None:
            from finhive_app.infrastructure.moved_data import refuse_waiting_data

            refuse_waiting_data()  # never an empty ledger beside the older version's
            url = resolve_database_url(sqlite_path=DB_PATH)
        else:
            url = URL.create("sqlite", database=str(db_path))

        # Create required directories, including the SQLite file's own parent
        # when it differs from DATA_DIR (a demo DB living elsewhere).
        folders = [DATA_DIR, LOG_DIR, BACKUP_DIR, EXPORT_DIR]
        if is_sqlite(url):
            folders.append(Path(url.database or "").parent)
        for d in folders:
            d.mkdir(parents=True, exist_ok=True)

        cls._engine = create_database_engine(url)
        # The metrics tables are left to Alembic 0003 (idempotent), so two
        # instances starting at once cannot race to create them here. For the
        # other tables the same holds under the #111 upgrade lock (review N1,
        # Q157): two start-ups on a fresh data folder take turns, so neither
        # fails with "table securities already exists". The lock is re-entrant per
        # thread and is released before `upgrade_ledger` asks for it again.
        from finhive_app.infrastructure.alembic_migrations import ledger_upgrade_lock

        with ledger_upgrade_lock(cls._engine):
            refuse_ledger_in_public(cls._engine)  # before anything is made (C2 review S4)
            ensure_schema(cls._engine)  # T8: schema `finhive` first (Postgres; SQLite: nothing)
            waiting = tables_waiting_for_rename(cls._engine)
            Base.metadata.create_all(
                cls._engine,
                tables=[
                    t
                    for t in Base.metadata.sorted_tables
                    if t.name not in ALEMBIC_ONLY_TABLES and t.name not in waiting
                ],
            )
        cls._SessionLocal = sessionmaker(bind=cls._engine, expire_on_commit=False)

    @classmethod
    def get_session(cls) -> Session:
        if cls._SessionLocal is None:
            raise RuntimeError("DatabaseSession not initialized. Call initialize() first.")
        return cls._SessionLocal()

    @classmethod
    def get_engine(cls):
        return cls._engine
