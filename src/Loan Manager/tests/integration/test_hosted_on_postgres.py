"""The hosted service on a Postgres ledger (lane STACK-FIX, items 1 to 4).

Each test gets a database of its own on the server that `FINHIVE_TEST_POSTGRES_URL` names, and
skips when it is unset. The hosted settings and the master key come from the environment, as
Cloud Run gives them.
"""

from __future__ import annotations

import base64
from collections import Counter
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle
from loan_manager.api.app import create_app
from loan_manager.api.lifecycle import StartupError
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.seed import demo_seed
from sqlalchemy.engine import URL

from tests import postgres_support as pg

KEY = base64.b64encode(b"\x31" * 32).decode()


@pytest.fixture
def pg_ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """`FINHIVE_DATABASE_URL` set to a fresh database, and the hosted settings and the master
    key in the environment, as the hosted service runs."""
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        monkeypatch.setenv(config.DATABASE_URL_ENV, url.render_as_string(hide_password=False))
        monkeypatch.delenv(config.GO_LIVE_ENV, raising=False)
        monkeypatch.setenv(config.HOSTED_ENV, "1")
        monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
        monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
        monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
        monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", KEY)
        try:
            yield url
        finally:
            engine = DatabaseSession.get_engine()
            if engine is not None:
                engine.dispose()


def _start() -> None:
    with TestClient(create_app()):
        pass


def _seed(*args: str) -> int:
    """The seeder's exit code; an argument error (argparse exits 2) counts as 2."""
    try:
        return demo_seed.main(list(args))
    except SystemExit as exit_:
        return int(exit_.code or 0)


# ---- item 1: the demo seed writes through the configured database ---------------------------


def test_a_seeded_postgres_ledger_starts_hosted_without_go_live(pg_ledger: URL) -> None:
    assert _seed() == 0
    _start()  # the T12 gate passes: the demo mark is in Postgres. Does not raise.


def test_the_server_seeder_leaves_a_pending_report_with_3_to_5_rows_of_one_borrower(
    pg_ledger: URL,
) -> None:
    """Q196 item 4: the demo report, written through the server ledger like the file seeder's."""
    assert _seed() == 0
    session = DatabaseSession.get_session()
    try:
        reports = SqlAlchemyUnitOfWork(session).reports.get_all_pending()
    finally:
        session.close()
    assert len(reports) == 1
    rows_per_borrower = Counter(rec.borrower_name for rec in reports[0].records)
    assert any(3 <= n <= 5 for n in rows_per_borrower.values()), rows_per_borrower


def test_an_unseeded_postgres_ledger_still_refuses_in_hosted_mode(pg_ledger: URL) -> None:
    with pytest.raises(StartupError) as refused:
        _start()
    assert str(refused.value) == lifecycle.NOT_DEMO_STEP


def test_the_seeder_refuses_a_postgres_ledger_that_already_holds_data(pg_ledger: URL) -> None:
    assert _seed() == 0
    assert _seed() == 1  # a second run would write the same references again


def test_an_explicit_db_file_is_still_the_file_seeder(pg_ledger: URL, tmp_path) -> None:
    assert _seed("--db", str(tmp_path / "demo.db")) == 0
    assert (tmp_path / "demo.db").exists()
    with pytest.raises(StartupError):  # and the server ledger was not touched
        _start()


def test_replace_is_refused_on_a_server_ledger(pg_ledger: URL) -> None:
    assert _seed("--replace") == 1


# ---- item 2: the key check reads through the engine, and the hosted key is the environment's --


def test_a_hosted_start_with_the_wrong_key_beside_encrypted_rows_refuses(
    pg_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _seed() == 0  # encrypted under KEY
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x32" * 32).decode())
    with pytest.raises(StartupError) as refused:
        _start()
    assert "encryption key is not usable" in str(refused.value)


def test_a_hosted_start_with_no_key_in_the_environment_refuses_and_makes_no_key(
    pg_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FINHIVE_KEY_VERSION")
    monkeypatch.delenv("FINHIVE_MASTER_KEY_V1")
    with pytest.raises(StartupError) as refused:
        _start()
    assert "encryption key is not usable" in str(refused.value)
    assert not config.KEY_FILE.exists()


def test_the_right_key_starts_beside_the_encrypted_rows(pg_ledger: URL) -> None:
    assert _seed() == 0
    _start()


def test_the_seeder_run_outside_hosted_mode_makes_no_key_for_a_server_ledger(
    pg_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(config.HOSTED_ENV)
    monkeypatch.delenv("FINHIVE_KEY_VERSION")
    monkeypatch.delenv("FINHIVE_MASTER_KEY_V1")
    assert _seed() == 1
    assert not config.KEY_FILE.exists()


# ---- item 6: the upgrade command asks for the A6 backup on a server database ----------------


def test_the_upgrade_command_refuses_a_server_database_without_the_backup_flag(
    pg_ledger: URL, capsys
) -> None:
    from loan_manager.tools import upgrade_ledger
    from sqlalchemy import create_engine, inspect

    assert upgrade_ledger.main([]) == 1
    assert "A6" in capsys.readouterr().err
    engine = create_engine(pg_ledger)
    try:
        assert inspect(engine).get_table_names() == []  # nothing was opened, nothing created
    finally:
        engine.dispose()


def test_the_upgrade_command_runs_on_a_server_database_with_the_flag(
    pg_ledger: URL, capsys
) -> None:
    from loan_manager.infrastructure.alembic_migrations import pending_upgrade
    from loan_manager.tools import upgrade_ledger

    assert upgrade_ledger.main(["--backup-confirmed"]) == 0
    assert "at head" in capsys.readouterr().out
    engine = DatabaseSession.get_engine()
    assert engine.dialect.name == "postgresql" and pending_upgrade(engine) is None
