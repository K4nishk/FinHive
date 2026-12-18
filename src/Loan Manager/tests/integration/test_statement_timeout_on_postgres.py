"""A hosted ledger connection stops a statement below the request's time limit (C2 review S2).

The 504 cannot stop a sync route's worker thread, so a query that runs on would hold the thread
and its locks. Hosted mode gives each new Postgres connection a `statement_timeout` of 0.9 R.
Each test gets a database of its own on the server `FINHIVE_TEST_POSTGRES_URL` names.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from loan_manager import config
from loan_manager.infrastructure.database.database_url import create_database_engine
from sqlalchemy import text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import DBAPIError

from tests import postgres_support as pg


@pytest.fixture
def server() -> URL:
    url = pg.server_url_for_tests()
    if url is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    return url


@pytest.fixture
def engine_for(server: URL, monkeypatch: pytest.MonkeyPatch) -> Iterator:
    engines: list[Engine] = []

    def build(*, hosted: bool, timeout: str | None = None) -> Engine:
        monkeypatch.delenv(config.HOSTED_ENV, raising=False)
        monkeypatch.delenv(config.REQUEST_TIMEOUT_ENV, raising=False)
        if hosted:
            monkeypatch.setenv(config.HOSTED_ENV, "1")
        if timeout is not None:
            monkeypatch.setenv(config.REQUEST_TIMEOUT_ENV, timeout)
        engine = create_database_engine(server)
        engines.append(engine)
        return engine

    yield build
    for engine in engines:
        engine.dispose()


def test_a_hosted_connection_has_a_statement_timeout_below_the_request_limit(engine_for) -> None:
    with engine_for(hosted=True).connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar() == "108s"  # 0.9 x 120 s


def test_a_statement_that_runs_past_it_is_cancelled_by_the_server(engine_for) -> None:
    started = time.monotonic()
    with (
        engine_for(hosted=True, timeout="2").connect() as conn,  # 0.9 x 2 s = 1.8 s
        pytest.raises(DBAPIError) as stopped,
    ):
        conn.execute(text("SELECT pg_sleep(10)"))
    assert "statement timeout" in str(stopped.value.orig)
    assert time.monotonic() - started < 6


def test_outside_hosted_mode_the_server_default_stands(engine_for) -> None:
    with engine_for(hosted=False).connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar() == "0"
