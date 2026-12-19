"""A server database URL must use TLS and the Session pooler (STACK-FIX item 5, PG review S5, S6).

S5: libpq's default `sslmode=prefer` does not check the certificate, so a URL to a remote host
without `sslmode=verify-full` (lane TLS: `require` and `verify-ca` no longer pass; the CA file and
the rest of that rule are in test_database_url_verify_full.py) is refused. S6: the runtime holds a
session-level upgrade lock and psycopg prepares statements, both of which break behind Supabase's
Transaction pooler (port 6543), so that port on a remote host is refused with a message that
names the Session pooler.
Loopback and socket URLs (the test servers) are unchanged. No message quotes the URL.
"""

from __future__ import annotations

import os

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.database_url import (
    DatabaseUrlError,
    resolve_database_url,
)

REMOTE = "postgresql://postgres.abcref:s3cretpw@aws-0-ap-south-1.pooler.supabase.com:{port}/postgres"


@pytest.fixture(autouse=True)
def _ca_file(tmp_path, monkeypatch):
    """A remote URL needs the CA file too (lane TLS): any PEM certificate will do here."""
    ca = tmp_path / "ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\nMIIBfake\n-----END CERTIFICATE-----\n")
    monkeypatch.setenv(config.DATABASE_CA_FILE_ENV, str(ca))


def _resolve(url: str):
    return resolve_database_url({config.DATABASE_URL_ENV: url, **_ca_env()})


def _ca_env() -> dict[str, str]:
    return {config.DATABASE_CA_FILE_ENV: os.environ[config.DATABASE_CA_FILE_ENV]}


@pytest.mark.parametrize(
    "query",
    ["", "?sslmode=prefer", "?sslmode=allow", "?sslmode=disable", "?sslmode=require"],
)
def test_a_remote_url_without_a_strong_sslmode_is_refused(query: str) -> None:
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE.format(port=5432) + query)
    assert "sslmode=verify-full" in str(refused.value)
    for secret in ("s3cretpw", "abcref", "supabase.com"):
        assert secret not in str(refused.value)


def test_a_remote_session_pooler_url_with_verify_full_is_accepted() -> None:
    url = _resolve(REMOTE.format(port=5432) + "?sslmode=verify-full")
    assert url.drivername == "postgresql+psycopg" and url.port == 5432


def test_the_transaction_pooler_port_is_refused_and_the_message_names_the_session_pooler() -> None:
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE.format(port=6543) + "?sslmode=verify-full")
    text = str(refused.value)
    assert "Session pooler" in text and "5432" in text and "Transaction" in text
    for secret in ("s3cretpw", "abcref", "supabase.com"):
        assert secret not in text


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@127.0.0.1:54329/postgres",
        "postgresql://postgres@localhost:5432/postgres",
        "postgresql://postgres@[::1]:5432/postgres",
        "postgresql://postgres@/postgres?host=/tmp/some-socket-dir",
        "postgresql://postgres@127.0.0.1:6543/postgres",  # a local pooler of one's own
    ],
)
def test_a_local_test_server_needs_neither_tls_nor_the_session_pooler(url: str) -> None:
    assert _resolve(url).drivername == "postgresql+psycopg"


def test_a_host_given_in_the_query_counts_as_the_host() -> None:
    with pytest.raises(DatabaseUrlError):
        _resolve("postgresql://postgres@/postgres?host=db.example.com")


# ---- C2 review S3: the checks cannot be bypassed through query parameters libpq honours ----

SUPABASE = "postgresql://postgres:s3cretpw@db.abcref.supabase.co/postgres"


@pytest.mark.parametrize(
    "url",
    [
        # `port` in the query reaches the Transaction pooler past the URL's own port check
        SUPABASE + "?sslmode=verify-full&port=6543",
        # `hostaddr` sends the connection to another address; the named host looks local
        "postgresql://postgres:s3cretpw@localhost/postgres?hostaddr=203.0.113.9",
        # only the first of several hosts used to be checked; libpq falls through to the rest
        "postgresql://postgres:s3cretpw@/postgres?host=/tmp,db.abcref.supabase.co",
        "postgresql://postgres:s3cretpw@/postgres?host=localhost&host=db.abcref.supabase.co",
        "postgresql://postgres:s3cretpw@localhost,db.abcref.supabase.co/postgres",
    ],
)
def test_a_query_parameter_that_moves_the_connection_is_refused(url: str) -> None:
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(url)
    for secret in ("s3cretpw", "abcref", "supabase.co", "203.0.113.9"):
        assert secret not in str(refused.value)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres@/postgres?host=/tmp,localhost",
        "postgresql://postgres@/postgres?host=localhost&host=127.0.0.1",
        "postgresql://postgres@127.0.0.2:5432/postgres",  # all of 127/8 is loopback
        "postgresql://postgres@[::1]:5432/postgres",
    ],
)
def test_a_url_whose_every_host_is_local_is_accepted(url: str) -> None:
    assert _resolve(url).drivername == "postgresql+psycopg"


def test_a_remote_url_with_tls_and_the_session_port_is_still_accepted() -> None:
    assert _resolve(SUPABASE + "?sslmode=verify-full").host == "db.abcref.supabase.co"
