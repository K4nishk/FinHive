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
    url = url.set(drivername=POSTGRES_DRIVER)
    _refuse_unsafe_remote(url)
    return url


# libpq's `sslmode` values that encrypt AND refuse a server that cannot prove itself. `prefer`
# (the default) and `allow` fall back to plain text, and `require` alone does not check the
# certificate, but it is what Supabase documents for its pooler, so it is the floor here.
_STRONG_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
# Supabase's Transaction pooler. The Session pooler (and a direct connection) use 5432.
_TRANSACTION_POOLER_PORT = 6543
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _host_of(url: URL) -> str:
    """The host the connection goes to: the URL's, else the query's `host` (a socket folder or a
    name), else empty (libpq's default, a local socket)."""
    host = url.host
    if not host:
        queried = url.query.get("host", "")
        host = queried[0] if isinstance(queried, tuple) else queried
    return host or ""


def _is_local(host: str) -> bool:
    return not host or host.startswith("/") or host.lower() in _LOCAL_HOSTS


def _refuse_unsafe_remote(url: URL) -> None:
    """A server database on another machine needs TLS and the Session pooler (STACK-FIX 5).
    A loopback address or a socket folder is the owner's own test server and is left alone."""
    if _is_local(_host_of(url)):
        return
    sslmode = url.query.get("sslmode", "")
    sslmode = sslmode[0] if isinstance(sslmode, tuple) else sslmode
    if sslmode not in _STRONG_SSLMODES:
        raise DatabaseUrlError(
            "must carry sslmode=require (or verify-ca, verify-full) for a database on another "
            "machine: without it the connection can fall back to plain text"
        )
    if url.port == _TRANSACTION_POOLER_PORT:
        raise DatabaseUrlError(
            "points at Supabase's Transaction pooler (port 6543), which breaks the ledger's "
            "upgrade lock and prepared statements: use the Session pooler (port 5432) or the "
            "direct connection"
        )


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
