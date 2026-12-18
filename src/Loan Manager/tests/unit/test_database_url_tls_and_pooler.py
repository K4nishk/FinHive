"""A server database URL must use TLS and the Session pooler (STACK-FIX item 5, PG review S5, S6).

S5: libpq's default `sslmode=prefer` does not check the certificate, so a URL to a remote host
without `sslmode=require` (or stronger) is refused. S6: the runtime holds a session-level upgrade
lock and psycopg prepares statements, both of which break behind Supabase's Transaction pooler
(port 6543), so that port on a remote host is refused with a message that names the Session pooler.
Loopback and socket URLs (the test servers) are unchanged. No message quotes the URL.
"""

from __future__ import annotations

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.database_url import (
    DatabaseUrlError,
    resolve_database_url,
)

REMOTE = "postgresql://postgres.abcref:s3cretpw@aws-0-ap-south-1.pooler.supabase.com:{port}/postgres"


def _resolve(url: str):
    return resolve_database_url({config.DATABASE_URL_ENV: url})


@pytest.mark.parametrize("query", ["", "?sslmode=prefer", "?sslmode=allow", "?sslmode=disable"])
def test_a_remote_url_without_a_strong_sslmode_is_refused(query: str) -> None:
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE.format(port=5432) + query)
    assert "sslmode=require" in str(refused.value)
    for secret in ("s3cretpw", "abcref", "supabase.com"):
        assert secret not in str(refused.value)


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_a_remote_session_pooler_url_with_tls_is_accepted(mode: str) -> None:
    url = _resolve(REMOTE.format(port=5432) + f"?sslmode={mode}")
    assert url.drivername == "postgresql+psycopg" and url.port == 5432


def test_the_transaction_pooler_port_is_refused_and_the_message_names_the_session_pooler() -> None:
    with pytest.raises(DatabaseUrlError) as refused:
        _resolve(REMOTE.format(port=6543) + "?sslmode=require")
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
