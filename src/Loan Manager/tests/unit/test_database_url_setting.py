"""The one database setting, `FINHIVE_DATABASE_URL` (lane PG, slice 0).

Unset means the SQLite file of today. A Postgres URL is used only with the pinned driver
(psycopg 3). The URL's password never reaches a log line or an exception's text.
No test here opens a connection: the engine is lazy, so Postgres need not run.
"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

import pytest
from loan_manager import config
from loan_manager.infrastructure.database import session as session_module
from loan_manager.infrastructure.database.database_url import (
    DatabaseUrlError,
    create_database_engine,
    resolve_database_url,
)

SECRET = "s3cret-Pa55word-xyz"  # noqa: S105 - made up; the tests look for it in error text
PG_URL = f"postgresql://finhive:{SECRET}@db.example.invalid:5432/finhive"


def _all_text(exc: BaseException) -> str:
    """Every line Python would print for `exc`, causes and contexts included."""
    return "".join(traceback.format_exception(exc))


def test_unset_setting_gives_todays_sqlite_url(tmp_path: Path) -> None:
    db = tmp_path / "ledger.db"
    url = resolve_database_url({"FINHIVE_DB_PATH": str(db)})
    assert url.drivername == "sqlite"
    assert url.database == str(db.resolve())


def test_blank_setting_gives_todays_sqlite_url() -> None:
    url = resolve_database_url({config.DATABASE_URL_ENV: "   "})
    assert url.drivername == "sqlite"
    assert url.database == str(config.DEFAULT_DB_PATH)


def test_a_postgres_url_is_used_with_the_pinned_driver() -> None:
    url = resolve_database_url({config.DATABASE_URL_ENV: PG_URL})
    assert url.drivername == "postgresql+psycopg"
    assert url.host == "db.example.invalid"
    assert url.database == "finhive"
    engine = create_database_engine(url)
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
    finally:
        engine.dispose()


def test_a_postgres_engine_hides_bound_values_in_errors() -> None:
    engine = create_database_engine(resolve_database_url({config.DATABASE_URL_ENV: PG_URL}))
    try:
        assert engine.hide_parameters is True
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "raw",
    [
        f"postgresql+psycopg2://u:{SECRET}@h/db",
        f"postgresql+asyncpg://u:{SECRET}@h/db",
        f"mysql://u:{SECRET}@h/db",
    ],
)
def test_a_driver_the_requirements_do_not_pin_is_refused(raw: str) -> None:
    with pytest.raises(DatabaseUrlError):
        resolve_database_url({config.DATABASE_URL_ENV: raw})


@pytest.mark.parametrize(
    "raw",
    [
        f"postgresql://finhive:{SECRET}@db.example.invalid:notaport/finhive",
        f"not a url {SECRET}",
        f"mysql://u:{SECRET}@h/db",
    ],
)
def test_the_password_never_appears_in_an_exception_text(raw: str) -> None:
    with pytest.raises(DatabaseUrlError) as info:
        resolve_database_url({config.DATABASE_URL_ENV: raw})
    assert SECRET not in _all_text(info.value)


def test_the_password_never_appears_in_a_log_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    url = resolve_database_url({config.DATABASE_URL_ENV: PG_URL})
    engine = create_database_engine(url)
    try:
        logging.getLogger("lane-pg-probe").info("engine %s url %s", engine, engine.url)
        with pytest.raises(DatabaseUrlError):
            resolve_database_url({config.DATABASE_URL_ENV: f"pg://u:{SECRET}@h/db"})
    finally:
        engine.dispose()
    assert caplog.records, "the probe line was not captured"
    assert all(SECRET not in r.getMessage() for r in caplog.records)
    assert SECRET not in repr(engine)


def test_the_session_builds_its_engine_from_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[str] = []
    real = session_module.create_database_engine

    def spy(url):
        built.append(url.drivername)
        return real(url)

    monkeypatch.setattr(session_module, "create_database_engine", spy)
    monkeypatch.setattr(session_module, "DB_PATH", tmp_path / "ledger.db")
    for name in ("DATA_DIR", "LOG_DIR", "BACKUP_DIR", "EXPORT_DIR"):
        monkeypatch.setattr(session_module, name, tmp_path / name.lower())
    monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)
    try:
        session_module.DatabaseSession.initialize()
        assert built == ["sqlite"]
        assert session_module.DatabaseSession.get_engine().url.database == str(
            tmp_path / "ledger.db"
        )
    finally:
        engine = session_module.DatabaseSession.get_engine()
        if engine is not None:
            engine.dispose()
        session_module.DatabaseSession._engine = None
        session_module.DatabaseSession._SessionLocal = None


def test_a_postgres_ledger_writes_no_upgrade_lock_file_named_after_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loan_manager.infrastructure.alembic_migrations import ledger_upgrade_lock

    monkeypatch.chdir(tmp_path)
    engine = create_database_engine(resolve_database_url({config.DATABASE_URL_ENV: PG_URL}))
    try:
        with ledger_upgrade_lock(engine):
            pass
    finally:
        engine.dispose()
    assert list(tmp_path.iterdir()) == []
