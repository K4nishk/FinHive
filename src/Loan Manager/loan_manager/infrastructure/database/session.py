from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.engine.base import Engine
from sqlalchemy.orm import Session, sessionmaker

from loan_manager.config import BACKUP_DIR, DATA_DIR, DB_PATH, EXPORT_DIR, LOG_DIR
from loan_manager.infrastructure.database.models import Base


ALEMBIC_ONLY_TABLES = frozenset({"metrics_events", "metrics_daily", "spend_ledger"})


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
    A SAVEPOINT issued before that (the loan repository uses one per insert,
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


def configure_sqlite_transactions(engine: Engine) -> Engine:
    """Make a rollback undo every insert of a unit of work on SQLite,
    savepoints included. Every SQLite engine that repositories write through
    must have it: the app's (below) and the tests'."""
    event.listen(engine, "savepoint", _begin_before_first_savepoint)
    return engine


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
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    return configure_sqlite_transactions(engine)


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
        db_path = DB_PATH if db_path is None else db_path

        # Create required directories, including db_path's own parent when
        # it differs from DATA_DIR (a demo DB living elsewhere).
        for d in [DATA_DIR, LOG_DIR, BACKUP_DIR, EXPORT_DIR, db_path.parent]:
            d.mkdir(parents=True, exist_ok=True)

        cls._engine = create_sqlite_engine(db_path)
        # The metrics tables are left to Alembic 0003 (idempotent), so two
        # instances starting at once cannot race to create them here.
        Base.metadata.create_all(
            cls._engine,
            tables=[t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES],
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
