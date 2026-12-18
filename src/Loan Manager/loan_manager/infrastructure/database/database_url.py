"""Which database the ledger lives in (lane PG, slice 0).

`FINHIVE_DATABASE_URL` (read by `config.database_url_setting`) unset: the SQLite file of today.
Set: a Postgres URL, driven by psycopg 3, the one Postgres driver `requirements.txt` pins.
The URL holds a password, so no error raised here carries it or the text it came from.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Engine, make_url

from loan_manager import config
from loan_manager.infrastructure.database.schema import pin_search_path

POSTGRES_DRIVER = "postgresql+psycopg"
# A bare `postgresql://` (what Supabase shows) means the pinned driver; any other driver is refused.
_ACCEPTED_POSTGRES = frozenset({"postgresql", POSTGRES_DRIVER})


class DatabaseUrlError(ValueError):
    """`FINHIVE_DATABASE_URL` is not a URL this app accepts. A fixed sentence: it never quotes
    the setting, which holds a password."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"{config.DATABASE_URL_ENV} {reason}")


def resolve_database_url(
    env: Mapping[str, str] | None = None, sqlite_path: Path | None = None
) -> URL:
    """The ledger's URL. Unset setting: `sqlite_path`, else the SQLite file `config` resolves
    (`FINHIVE_DB_PATH` or the default). Set: a `postgresql+psycopg` URL, or `DatabaseUrlError`."""
    raw = config.database_url_setting(env)
    if raw is None:
        path = config.resolve_db_path(env) if sqlite_path is None else sqlite_path
        return URL.create("sqlite", database=str(path))
    try:
        url = make_url(raw)
        url.port  # noqa: B018 - a bad port raises here, inside the guard, not later
    except Exception:  # noqa: BLE001 - the parser's text quotes the whole URL, password included
        raise DatabaseUrlError("is not a database URL") from None
    if url.drivername not in _ACCEPTED_POSTGRES:
        raise DatabaseUrlError("must be a postgresql:// URL (driver psycopg)")
    return url.set(drivername=POSTGRES_DRIVER)


def is_sqlite(url: URL) -> bool:
    return url.get_backend_name() == "sqlite"


def create_database_engine(url: URL) -> Engine:
    """The ledger's engine. SQLite: `create_sqlite_engine`, unchanged (WAL, transaction hooks).
    Postgres: psycopg 3, bound values hidden from error text, stale connections replaced."""
    if is_sqlite(url):
        from loan_manager.infrastructure.database.session import create_sqlite_engine

        return create_sqlite_engine(Path(url.database or ""))
    engine = create_engine(url, echo=False, hide_parameters=True, pool_pre_ping=True)
    # T8 (H-Q33): every connection searches schema `finhive` only, never `public`.
    event.listen(engine, "connect", pin_search_path)
    return engine
