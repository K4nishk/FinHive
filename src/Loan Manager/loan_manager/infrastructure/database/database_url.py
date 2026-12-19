"""Which database the ledger lives in (lane PG, slice 0).

`FINHIVE_DATABASE_URL` (read by `config.database_url_setting`) unset: the SQLite file of today.
Set: a Postgres URL, driven by psycopg 3, the one Postgres driver `requirements.txt` pins.
The URL holds a password, so no error raised here carries it or the text it came from.
"""

from __future__ import annotations

import ipaddress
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
    return _checked_remote(url, env)


# A database on another machine is reached with `sslmode=verify-full` and nothing weaker. `require`
# encrypts but accepts any certificate, so a machine in the middle can show its own. `verify-ca`
# checks the CA but not the host name, and Supabase's CA signs certificates for every project, so a
# certificate for somebody else's project would pass it. The CA file comes from
# `FINHIVE_DATABASE_CA_FILE` (never from the URL) and is handed to libpq as `sslrootcert`.
_REMOTE_SSLMODE = "verify-full"
_CA_FILE_MAX_BYTES = 256 * 1024
_PEM_CERTIFICATE = b"-----BEGIN CERTIFICATE-----"
# Supabase's Transaction pooler. The Session pooler (and a direct connection) use 5432.
_TRANSACTION_POOLER_PORT = 6543
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _query_values(url: URL, key: str) -> tuple[str, ...]:
    value = url.query.get(key, ())
    return (value,) if isinstance(value, str) else tuple(value)


def _hosts_of(url: URL) -> list[str]:
    """Every host the connection may go to: the URL's, and each entry of the query's `host`
    (repeated, or a comma list, which libpq tries in turn). Empty means libpq's default, a local
    socket."""
    entries = [url.host or "", *_query_values(url, "host")]
    return [h.strip() for entry in entries for h in entry.split(",")] or [""]


def _is_local(host: str) -> bool:
    if not host or host.startswith("/") or host.lower() in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback  # all of 127/8, and ::1
    except ValueError:
        return False


def _ca_file(env: Mapping[str, str] | None) -> Path:
    """The CA file `FINHIVE_DATABASE_CA_FILE` names, or `DatabaseUrlError`. One sentence for every
    way the file can be wrong, and it never quotes the path."""
    raw = config.database_ca_file_setting(env)
    if raw is None:
        raise DatabaseUrlError(
            f"names a database on another machine, so {config.DATABASE_CA_FILE_ENV} must name "
            "the CA certificate file that sslmode=verify-full checks the server against"
        )
    unusable = DatabaseUrlError(
        f"names a database on another machine, but {config.DATABASE_CA_FILE_ENV} is not the "
        "absolute path of a readable PEM certificate file (under 256 KiB)"
    )
    path = Path(raw)
    if not path.is_absolute():
        raise unusable from None
    try:
        with path.open("rb") as handle:
            head = handle.read(_CA_FILE_MAX_BYTES + 1)
    except OSError:  # a missing file, a folder, a permission: the text of the error names the path
        raise unusable from None
    if len(head) > _CA_FILE_MAX_BYTES or _PEM_CERTIFICATE not in head:
        raise unusable from None
    return path


def _checked_remote(url: URL, env: Mapping[str, str] | None) -> URL:
    """A server database on another machine needs `sslmode=verify-full`, the CA file and the
    Session pooler (STACK-FIX 5, lane TLS). Returns the URL with `sslrootcert` added. A loopback
    address or a socket folder is the owner's own test server and is returned as it is."""
    # `hostaddr` and `port` in the query override the URL's own host and port, past every check
    # below, so they are not accepted at all (C2 review S3).
    for moves_the_connection in ("hostaddr", "port"):
        if moves_the_connection in url.query:
            raise DatabaseUrlError(
                f"must not carry a {moves_the_connection}= query parameter: it overrides the "
                "host and port that are checked; put the address in the URL itself"
            )
    if all(_is_local(h) for h in _hosts_of(url)):
        return url
    if _query_values(url, "sslmode") != (_REMOTE_SSLMODE,):
        raise DatabaseUrlError(
            f"must carry sslmode={_REMOTE_SSLMODE} for a database on another machine, with "
            f"{config.DATABASE_CA_FILE_ENV} naming the CA file: without it the connection does "
            "not check who answers"
        )
    if "sslrootcert" in url.query:
        raise DatabaseUrlError(
            "must not carry a sslrootcert= query parameter: give the CA file in "
            f"{config.DATABASE_CA_FILE_ENV} instead"
        )
    if url.port == _TRANSACTION_POOLER_PORT:
        raise DatabaseUrlError(
            "points at Supabase's Transaction pooler (port 6543), which breaks the ledger's "
            "upgrade lock and prepared statements: use the Session pooler (port 5432) or the "
            "direct connection"
        )
    return url.update_query_dict({"sslrootcert": str(_ca_file(env))})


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
    event.listen(engine, "connect", _pin_statement_timeout)
    return engine


def _pin_statement_timeout(dbapi_connection, _connection_record) -> None:
    """Hosted mode: `SET statement_timeout` on every new connection, below the request's own time
    limit, so a query behind a 504 stops by itself and does not hold a worker thread or a lock
    (C2 review S2). Not hosted: nothing, the server's default stands. An integer, so it is
    written into the statement without a bound value."""
    milliseconds = config.statement_timeout_ms()
    if milliseconds is None:
        return
    previous = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    try:
        dbapi_connection.execute(f"SET statement_timeout = {int(milliseconds)}")
    finally:
        dbapi_connection.autocommit = previous
