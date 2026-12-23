"""Alembic for the desktop ledger (ARB D-19 item 13), the smallest wiring.

The ledger's older tables still come from `Base.metadata.create_all` (see
`DatabaseSession.initialize`). Alembic starts here, with `memberships`. Run
`upgrade_to_head(engine)`; there is no alembic.ini.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Engine

from loan_manager.infrastructure import file_lock

SCRIPT_LOCATION = Path(__file__).parent

logger = logging.getLogger(__name__)

# How long a start-up waits for another process that is upgrading the same ledger (#111).
UPGRADE_LOCK_WAIT_SECONDS = 60.0
_LOCK_POLL_SECONDS = 0.05


class LedgerUpgradeBusyError(RuntimeError):
    """Another process held the upgrade lock for the whole wait. A fixed sentence: it names no
    path and carries no cause, so it is safe to log and to show."""

    def __init__(self) -> None:
        super().__init__("another FinHive is still bringing the ledger up to date")


_held = threading.local()  # the lock files THIS thread holds: a nested ask goes straight through


@contextlib.contextmanager
def ledger_upgrade_lock(engine: Engine, wait_seconds: float | None = None) -> Iterator[None]:
    """Hold an exclusive lock on the ledger's upgrade, across processes (#111).

    Two copies of the desktop started together both used to upgrade the same ledger, and one
    failed. Now one upgrades while the other waits, then finds the ledger at head and goes on.
    The lock is a file next to the ledger (`<ledger>.upgrade-lock`), taken with the operating
    system's own file lock. A process that waits `wait_seconds` (default
    `UPGRADE_LOCK_WAIT_SECONDS`) without getting it raises `LedgerUpgradeBusyError`.

    Asking again from the thread that holds it passes straight through, so `upgrade_ledger` can
    hold the lock around "is anything pending, back up, upgrade" and call `upgrade_to_head`
    inside. A ledger with no file (in memory) has nothing to race on and takes no lock.
    """
    database = engine.url.database
    if not database or database == ":memory:":
        yield
        return
    if engine.dialect.name != "sqlite":
        # A server database (lane PG): a Postgres session advisory lock, never a file (its name is
        # not a path). Same wait and the same error as the file lock below.
        with _server_upgrade_lock(engine, wait_seconds):
            yield
        return
    lock_path = Path(f"{database}.upgrade-lock")
    if not hasattr(_held, "paths"):
        _held.paths = {}
    held: dict[str, int] = _held.paths
    key = str(lock_path)
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    wait = UPGRADE_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds
    deadline = time.monotonic() + wait
    said_waiting = False
    with open(lock_path, "a+b") as handle:  # noqa: PTH123 - the handle is what is locked
        while True:
            try:
                file_lock.try_lock(handle)
                break
            except OSError as exc:
                if exc.errno not in file_lock.HELD_ERRNOS:
                    raise  # not "held": fail now, `main.py` reports the upgrade as failed
                if time.monotonic() >= deadline:
                    raise LedgerUpgradeBusyError from None
                if not said_waiting:
                    said_waiting = True
                    logger.warning(
                        "Another FinHive is updating the ledger: waiting up to %d s",
                        int(wait),
                    )
                time.sleep(_LOCK_POLL_SECONDS)
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            with contextlib.suppress(OSError):
                file_lock.unlock(handle)


# The advisory lock's key: any fixed bigint, the same in every process that upgrades a ledger.
SERVER_UPGRADE_LOCK_KEY = 0x46_48_55_50  # "FHUP"


@contextlib.contextmanager
def _server_upgrade_lock(engine: Engine, wait_seconds: float | None) -> Iterator[None]:
    """`pg_try_advisory_lock` on a connection of its own, polled until `wait_seconds` pass, then
    `LedgerUpgradeBusyError`. Re-entrant per thread, like the file lock. The lock ends with the
    session, so a process that dies mid-upgrade does not hold it."""
    from sqlalchemy import func, select

    if not hasattr(_held, "paths"):
        _held.paths = {}
    held: dict[str, int] = _held.paths
    key = "server:" + engine.url.render_as_string(hide_password=True)
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    wait = UPGRADE_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds
    deadline = time.monotonic() + wait
    said_waiting = False
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        while not conn.execute(select(func.pg_try_advisory_lock(SERVER_UPGRADE_LOCK_KEY))).scalar():
            if time.monotonic() >= deadline:
                raise LedgerUpgradeBusyError from None
            if not said_waiting:
                said_waiting = True
                logger.warning(
                    "Another FinHive is updating the ledger: waiting up to %d s", int(wait)
                )
            time.sleep(_LOCK_POLL_SECONDS)
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            conn.execute(select(func.pg_advisory_unlock(SERVER_UPGRADE_LOCK_KEY)))


def _config(connection) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    cfg.attributes["connection"] = connection
    return cfg


def upgrade_to_head(engine: Engine) -> None:
    """Upgrade to the latest revision. Under `ledger_upgrade_lock`: a process that waited for
    another to finish the upgrade finds the ledger at head, and Alembic then runs nothing."""
    with ledger_upgrade_lock(engine), engine.begin() as connection:
        command.upgrade(_config(connection), "head")


def pending_upgrade(engine: Engine) -> tuple[str, str] | None:
    """`(from, to)` when the ledger is a file with tables and Alembic has a revision still to
    run, else None. Each end is the revision's number (`0004`), or `base` for a ledger that was
    never stamped. A fresh or in-memory ledger has nothing worth copying, so it gives None."""
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import inspect

    database = engine.url.database
    if not database or database == ":memory:":
        return None
    with engine.connect() as connection:
        if not (set(inspect(connection).get_table_names()) - {"alembic_version"}):
            return None
        current = MigrationContext.configure(connection).get_current_revision()
    cfg = Config()
    cfg.set_main_option("script_location", str(SCRIPT_LOCATION))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    if current == head:
        return None
    return (_short(current), _short(head))


def pending_upgrade_on_server(engine: Engine) -> tuple[str, str] | None:
    """`(from, to)` when a SERVER database (not SQLite) has a revision still to run, else None.
    A brand-new ledger is exempt: no Alembic revision yet, no security and no deposit, so nothing is
    there to back
    up (`initialize`'s `create_all` has made the tables of a fresh database, which would
    otherwise read as pending from base). Q198: hosted start-up refuses a pending span, and the
    upgrade command is the only way through it."""
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import func, select

    from loan_manager.infrastructure.database.models import (
        DepositMetaModel,
        DepositModel,
        SecurityModel,
    )

    if engine.dialect.name == "sqlite":
        return None
    span = pending_upgrade(engine)
    if span is None:
        return None
    from loan_manager.infrastructure.database.session import tables_waiting_for_rename

    if tables_waiting_for_rename(engine):
        return span  # tables from before the rename (0018): never a brand-new ledger
    with engine.connect() as connection:
        never_stamped = MigrationContext.configure(connection).get_current_revision() is None
        if never_stamped and all(
            connection.scalar(select(func.count()).select_from(model)) == 0
            for model in (SecurityModel, DepositModel, DepositMetaModel)
        ):
            return None
    return span


def _short(revision: str | None) -> str:
    return revision.split("_", 1)[0] if revision else "base"


def upgrade_to(engine: Engine, revision: str) -> None:
    """Upgrade to `revision` and no further (a migration's own test starts from the one before)."""
    with engine.begin() as connection:
        command.upgrade(_config(connection), revision)


def downgrade_to(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        command.downgrade(_config(connection), revision)
