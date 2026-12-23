"""A ledger whose tables sit in `public` is refused, never silently shadowed (C2 review S4).

Lane PG's first layout kept every table in `public`. A database that ever ran that code holds its
rows there, with row-level security off and the Supabase Data API pointing at them. The service
used to make a fresh, empty ledger in `finhive` beside them and serve no securities. Now
`DatabaseSession.initialize` refuses, with a sentence that says how to move the tables. Each test
gets a database of its own on the server `FINHIVE_TEST_POSTGRES_URL` names, and skips when unset.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app
from loan_manager.api.lifecycle import StartupError
from loan_manager.infrastructure.database.schema import LedgerInPublicSchemaError
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.tools import check_rls
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, inspect
from sqlalchemy.engine import URL

from tests import postgres_support as pg


@pytest.fixture
def pg_ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        monkeypatch.setenv(config.DATABASE_URL_ENV, url.render_as_string(hide_password=False))
        monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
        monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x31" * 32).decode())
        try:
            yield url
        finally:
            engine = DatabaseSession.get_engine()
            if engine is not None:
                engine.dispose()


def _put_in_public(url: URL, *names: str) -> None:
    engine = create_engine(url)
    try:
        meta = MetaData()
        for name in names:
            Table(name, meta, Column("id", Integer, primary_key=True), schema="public")
        meta.create_all(engine)
    finally:
        engine.dispose()


def _tables_in(url: URL, schema: str) -> list[str]:
    engine = create_engine(url)
    try:
        return sorted(inspect(engine).get_table_names(schema=schema))
    finally:
        engine.dispose()


def test_a_ledger_in_public_refuses_and_makes_no_finhive_table(pg_ledger: URL) -> None:
    _put_in_public(pg_ledger, "securities", "security_history", "alembic_version")
    with pytest.raises(LedgerInPublicSchemaError) as refused:
        DatabaseSession.initialize()
    text = str(refused.value)
    assert "ALTER TABLE public.<table> SET SCHEMA finhive" in text
    assert "alembic_version, securities, security_history" in text  # table names only
    assert _tables_in(pg_ledger, "finhive") == []  # nothing was made beside them
    assert _tables_in(pg_ledger, "public") == ["alembic_version", "securities", "security_history"]


@pytest.mark.parametrize("name", ["loans", "loan_meta", "loan_history"])
def test_a_table_with_its_name_from_before_the_rename_is_refused_too(pg_ledger: URL, name) -> None:
    _put_in_public(pg_ledger, name)
    with pytest.raises(LedgerInPublicSchemaError, match=name):
        DatabaseSession.initialize()
    assert name in check_rls._model_table_names()


def test_the_hosted_start_refuses_with_that_sentence_not_the_could_not_open_one(
    pg_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
    monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
    _put_in_public(pg_ledger, "securities")
    with pytest.raises(StartupError) as refused, TestClient(create_app()):
        pass
    assert "SET SCHEMA finhive" in str(refused.value)
    assert "could not be opened" not in str(refused.value)


def test_a_public_schema_with_no_finhive_table_starts(pg_ledger: URL) -> None:
    _put_in_public(pg_ledger, "somebody_elses_table")
    DatabaseSession.initialize()  # does not raise
    assert "securities" in _tables_in(pg_ledger, "finhive")
    assert _tables_in(pg_ledger, "public") == ["somebody_elses_table"]


def test_an_empty_database_starts_and_public_stays_empty(pg_ledger: URL) -> None:
    DatabaseSession.initialize()
    assert _tables_in(pg_ledger, "public") == []


def test_the_upgrade_command_and_the_seeder_say_the_same_thing(pg_ledger: URL, capsys) -> None:
    from loan_manager.infrastructure.seed import demo_seed
    from loan_manager.tools import upgrade_ledger

    _put_in_public(pg_ledger, "securities")
    assert upgrade_ledger.main(["--backup-confirmed"]) == 1
    assert "SET SCHEMA finhive" in capsys.readouterr().err
    assert demo_seed.main([]) == 1
    assert _tables_in(pg_ledger, "finhive") == []
