"""One spend file per API key, outside every ledger (Q38, owner decision 2026-12-03).

Both caps (the monthly dollar cap and the daily call cap, ARB D-19 item 17 and Q21) count in
this file, not in a ledger. The desktop, the API, demo runs and live evals that use the same
key therefore share ONE count, whichever ledger, `FINHIVE_DB_PATH` or `FINHIVE_DATA_DIR`
they use.

- The file is named by a fingerprint of the key (a short SHA-256 prefix, `spend-<hex>.db`).
  The key itself is never in the name or in the file, and is never logged.
- It lives in a per-user folder outside the repo and outside `DATA_DIR`:
  macOS `~/Library/Application Support/FinHive/spend`, Windows `%LOCALAPPDATA%\\FinHive\\spend`,
  otherwise `~/.local/state/finhive/spend`. `FINHIVE_SPEND_DIR` overrides it (every test does).
- It makes its own schema on first use (`Table.create(checkfirst=True)`, no raw SQL), so no
  ledger has to be migrated first.
- The lock rules are the meter's own (`SqlAlchemySpendMeter`): the daily count and the
  monthly reservation happen in one write transaction (`BEGIN IMMEDIATE` through the engine's
  `begin` event in `session.py`).
- With no key, nothing creates or opens a spend file: a cloud call cannot be made without one,
  so a reservation is refused and every reading is zero.

The hosted phase (wave 5) decides its own store; the PostgreSQL advisory-lock path in the
meter is untouched.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import sys
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from loan_manager.application.agent.llm_port import LLMConfigError
from loan_manager.application.agent.llm_router import PersonLimit, SpendLedgerUnavailableError
from loan_manager.infrastructure.database.models import SpendLedgerModel
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.llm.settings import cloud_key_env
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter

logger = logging.getLogger(__name__)

SPEND_DIR_ENV = "FINHIVE_SPEND_DIR"
_FINGERPRINT_CHARS = 16
_CREATE_ATTEMPTS = 3


def key_fingerprint(key: str) -> str:
    """A short, one-way name for a key: the first 16 hex characters of its SHA-256."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:_FINGERPRINT_CHARS]


def default_spend_dir(*, platform: str, environ: Mapping[str, str], home: PurePath) -> PurePath:
    """The per-user spend folder for `platform` (`sys.platform`), `environ` and `home`.
    A pure function: it touches no disk, so a test can ask for every OS."""
    if platform == "darwin":
        return PurePosixPath(home) / "Library" / "Application Support" / "FinHive" / "spend"
    if platform.startswith("win"):
        local = environ.get("LOCALAPPDATA")
        base = PureWindowsPath(local) if local else PureWindowsPath(home) / "AppData" / "Local"
        return base / "FinHive" / "spend"
    return PurePosixPath(home) / ".local" / "state" / "finhive" / "spend"


def spend_dir(
    environ: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
    home: Path | None = None,
) -> Path:
    """Where the spend files live now: `FINHIVE_SPEND_DIR` if set, else the per-user folder."""
    environ = os.environ if environ is None else environ
    override = (environ.get(SPEND_DIR_ENV) or "").strip()
    if override:
        return Path(override).expanduser()
    return Path(
        default_spend_dir(
            platform=sys.platform if platform is None else platform,
            environ=environ,
            home=Path.home() if home is None else home,
        )
    )


def spend_file_for(key: str, directory: Path) -> Path:
    return directory / f"spend-{key_fingerprint(key)}.db"


def _create_schema(engine) -> None:
    """Make the one table, if it is not there. Two processes starting together may both try:
    the loser sees "already exists", and the next check finds the table."""
    for attempt in range(_CREATE_ATTEMPTS):
        try:
            SpendLedgerModel.__table__.create(bind=engine, checkfirst=True)
            return
        except OperationalError:
            if attempt + 1 == _CREATE_ATTEMPTS:
                raise


def open_spend_meter(
    key: str,
    directory: Path,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> tuple[SqlAlchemySpendMeter, Callable[[], None]]:
    """Open (and on first use create) the spend file for `key` in `directory`.
    Returns the meter and a function that disposes its engine."""
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            directory.chmod(0o700)
    engine = create_sqlite_engine(spend_file_for(key, directory))
    try:
        _create_schema(engine)
    except Exception:
        engine.dispose()
        raise
    meter = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False), now=now)
    return meter, engine.dispose


class KeyedSpendMeter:
    """The meter the router and the app use: it finds the spend file of the key in force NOW
    (read at each call, from `key_supplier`) and opens it on first use. Nothing is created or
    opened while there is no key."""

    def __init__(
        self,
        key_supplier: Callable[[], str | None],
        *,
        directory: Callable[[], Path] = spend_dir,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._key_supplier = key_supplier
        self._directory = directory
        self._now = now
        self._lock = threading.Lock()
        self._unavailable = 0
        self._open: dict[Path, tuple[SqlAlchemySpendMeter, Callable[[], None]]] = {}

    def _meter(self) -> SqlAlchemySpendMeter | None:
        key = (self._key_supplier() or "").strip()
        if not key:
            return None
        path = spend_file_for(key, self._directory())
        with self._lock:
            held = self._open.get(path)
            if held is None:
                held = open_spend_meter(key, path.parent, now=self._now)
                self._open[path] = held
            return held[0]

    def _required(self) -> SqlAlchemySpendMeter:
        try:
            meter = self._meter()
        except Exception as exc:  # noqa: BLE001 - the type name only; fail closed
            logger.warning("spend file not opened: %s", type(exc).__name__)
            raise SpendLedgerUnavailableError("the spend file could not be opened") from None
        if meter is None:
            raise SpendLedgerUnavailableError("no API key, so no spend file")
        return meter

    # -- SpendMeter ----------------------------------------------------------

    def month_to_date_usd(self) -> Decimal:
        meter = self._meter_or_none()
        return Decimal(0) if meter is None else meter.month_to_date_usd()

    def recorded_usd(self) -> Decimal:
        return self.month_to_date_usd()

    def calls_today(self, *, strict: bool = False) -> int:
        """Calls counted today. A reading for a screen shows 0 when the file cannot be opened.
        `strict=True` (a pre-flight) raises `SpendLedgerUnavailableError` instead, so a run
        never starts on a count it could not read."""
        if not strict:
            meter = self._meter_or_none()
            return 0 if meter is None else meter.calls_today()
        meter = self._required()
        try:
            return meter.calls_today()
        except Exception as exc:  # noqa: BLE001 - the type name only; fail closed
            logger.warning("spend file not read: %s", type(exc).__name__)
            self._unavailable += 1
            raise SpendLedgerUnavailableError("the spend file could not be read") from None

    @property
    def unavailable_count(self) -> int:
        """How many reservations or strict readings the spend file refused because it could not
        be used (a live run stops when this goes up)."""
        return self._unavailable

    def _meter_or_none(self) -> SqlAlchemySpendMeter | None:
        """For readings only (the Health view, a pre-flight): a file that cannot be opened
        reads as nothing to show, never as a crash. A reservation does not use this."""
        try:
            return self._meter()
        except Exception as exc:  # noqa: BLE001
            logger.warning("spend file not opened: %s", type(exc).__name__)
            return None

    # -- SpendLedger ---------------------------------------------------------

    def reserve(
        self,
        turn_id: str,
        estimate: Decimal,
        cap: Decimal,
        daily_cap: int | None = None,
        person: PersonLimit | None = None,
    ) -> str:
        try:
            return self._required().reserve(turn_id, estimate, cap, daily_cap, person)
        except SpendLedgerUnavailableError:
            self._unavailable += 1
            raise

    def settle(self, reservation_id: str, actual: Decimal) -> None:
        meter = self._meter_or_none()
        if meter is not None:
            meter.settle(reservation_id, actual)

    def end_turn(self, turn_id: str) -> None:
        return None

    def close(self) -> None:
        """Dispose every engine this meter opened. Safe to call twice."""
        with self._lock:
            held, self._open = list(self._open.values()), {}
        for _meter, dispose in held:
            with contextlib.suppress(Exception):
                dispose()


def keyed_spend_meter(
    router_settings,
    *,
    environ: Mapping[str, str] | None = None,
    directory: Callable[[], Path] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> KeyedSpendMeter:
    """The meter for `router_settings`' cloud key, read from `environ` (default the process
    environment) at each call."""
    # The folder is a property of the process (the user, `FINHIVE_SPEND_DIR`), never of the
    # `environ` a caller passes for the key: a stub environment must not send it to the real folder.
    return KeyedSpendMeter(
        _key_reader(router_settings, environ), directory=directory or spend_dir, now=now
    )


def _key_reader(router_settings, environ: Mapping[str, str] | None) -> Callable[[], str | None]:
    """The function that reads the cloud key in force now (`environ`, default the process
    environment). Routes on different keys: it raises the configuration error, so no count is
    right and none is used."""
    try:
        env_name, mixed = cloud_key_env(router_settings), None
    except LLMConfigError as exc:
        env_name, mixed = None, exc

    def key() -> str | None:
        if mixed is not None:
            raise mixed
        source = os.environ if environ is None else environ
        return source.get(env_name) if env_name else None

    return key


class DatabaseSpendMeter(KeyedSpendMeter):
    """The same meter with its rows in the server database (T5, T10): a hosted container's disk
    is lost at each restart, so a count in a file would reset the daily cap with it.

    The rows are the ledger database's own `spend_ledger` table (Alembic 0014, schema `finhive`).
    The count is shared by every process that uses the database, whatever the key: unlike the
    per-key file, a new key does not start a new day, which fails towards fewer calls. Each
    reservation takes the meter's transaction-scoped advisory lock (`SqlAlchemySpendMeter`),
    counts the day and writes its row in one transaction, so two instances cannot both take the
    last call. With no key nothing is reserved, as with the file. The engine belongs to
    `DatabaseSession`: `close()` does not dispose it.
    """

    def __init__(
        self,
        key_supplier: Callable[[], str | None],
        engine,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        super().__init__(key_supplier, now=now)
        self._shared = SqlAlchemySpendMeter(
            sessionmaker(bind=engine, expire_on_commit=False), now=now, per_person=True
        )

    def _meter(self) -> SqlAlchemySpendMeter | None:
        return self._shared if (self._key_supplier() or "").strip() else None

    def close(self) -> None:
        return None


def spend_meter_for(
    router_settings,
    engine,
    *,
    environ: Mapping[str, str] | None = None,
    directory: Callable[[], Path] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> KeyedSpendMeter:
    """The meter for the ledger on `engine`: a server database (Postgres) counts in the database;
    SQLite (the desktop, and any engine that is not a server) keeps the file meter, unchanged."""
    if engine is not None and engine.dialect.name != "sqlite":
        return DatabaseSpendMeter(_key_reader(router_settings, environ), engine, now=now)
    return keyed_spend_meter(router_settings, environ=environ, directory=directory, now=now)
