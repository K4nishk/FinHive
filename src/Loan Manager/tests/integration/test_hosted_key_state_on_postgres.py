"""The hosted key's due date on a Postgres ledger (lane KEYDUE items 1, 3 and 4, Q199).

Each test gets a database of its own on the server that `FINHIVE_TEST_POSTGRES_URL` names and
skips when it is unset. The hosted settings and the master key come from the environment, as
Cloud Run gives them. The keys here are made up for these tests. No mail leaves: the sender is a
fake.
"""

from __future__ import annotations

import base64
import logging
import re
from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app
from loan_manager.container import Container
from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
from loan_manager.infrastructure.database import database_url, row_security
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.schema import ensure_schema
from loan_manager.infrastructure.database.session import ALEMBIC_ONLY_TABLES, DatabaseSession
from loan_manager.infrastructure.security import hosted_key_state as hks
from loan_manager.infrastructure.security import key_reminders
from loan_manager.infrastructure.security.key_provider import set_active_key_ring
from loan_manager.infrastructure.seed import demo_seed
from loan_manager.tools import rotate_server_key
from sqlalchemy import text, update
from sqlalchemy.engine import URL, Engine

from tests import postgres_support as pg
from tests.integration.test_rotate_server_key_on_postgres import (
    B64_NEW,
    B64_OLD,
    NEW_ONLY,
    OLD_RING,
)
from tests.unit.infrastructure.test_key_rotation import _write_rows

KEY = base64.b64encode(b"\x31" * 32).decode()
TODAY = date.today()
A1, A2 = "owner@example.org", "client.finance@example.org"


@pytest.fixture
def pg_ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A fresh database, the hosted settings and a master key in the environment."""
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


def _engine() -> Engine:
    engine = DatabaseSession.get_engine()
    assert engine.dialect.name == "postgresql"
    return engine


def _seed_and_start() -> None:
    assert demo_seed.main([]) == 0
    _start()


# ---- the table (migration 0015) ---------------------------------------------------------------


def test_the_migration_makes_the_table_in_schema_finhive_with_row_level_security(
    pg_ledger: URL,
) -> None:
    assert demo_seed.main([]) == 0
    DatabaseSession.initialize()
    engine = _engine()
    with engine.connect() as conn:
        where = conn.execute(
            text("SELECT table_schema FROM information_schema.tables"
                 " WHERE table_name = 'hosted_key_state'")
        ).all()
        column_type = conn.execute(
            text("SELECT data_type FROM information_schema.columns"
                 " WHERE table_name = 'hosted_key_state' AND column_name = 'reminder_addresses_ct'")
        ).scalar()
    assert [row[0] for row in where] == ["finhive"]
    assert column_type == "bytea"  # the addresses are an encrypted blob, never text
    assert "hosted_key_state" in row_security.finhive_tables(engine)
    assert row_security.tables_without_rls(engine) == []


def test_the_table_only_ever_holds_row_one(pg_ledger: URL) -> None:
    from sqlalchemy.exc import IntegrityError

    assert demo_seed.main([]) == 0
    DatabaseSession.initialize()
    engine = _engine()
    assert hks.ensure(engine, today=TODAY, key_version=1)
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text("INSERT INTO hosted_key_state (id, rotated_on, rotated_key_version, key_version,"
                 " updated_at) VALUES (2, now(), 1, 1, now())")
        )


# ---- the first hosted start -------------------------------------------------------------------


def test_a_hosted_start_with_no_date_counts_from_that_day_and_a_later_start_keeps_it(
    pg_ledger: URL,
) -> None:
    _seed_and_start()
    state = hks.read(_engine())
    assert state is not None
    assert (state.rotated_on, state.rotated_key_version) == (TODAY, 1)
    assert state.due_on == TODAY + timedelta(days=365)
    older = TODAY - timedelta(days=100)
    with _engine().begin() as conn:
        conn.execute(update(hks._T).values(rotated_on=older))
    _start()
    assert hks.read(_engine()).rotated_on == older  # a restart never moves it


def test_the_container_reports_the_year_the_countdown_and_the_stage(pg_ledger: URL) -> None:
    _seed_and_start()
    container = Container()
    status = container.key_status()
    assert (status.source, status.hosted) == ("environment", True)
    assert (status.rotated_on, status.due_on) == (TODAY, TODAY + timedelta(days=365))
    assert (status.days_left, status.banner) == (365, None)
    for ago, stage in ((335, "due_30"), (358, "due_7"), (363, "due_2"), (366, "overdue")):
        with _engine().begin() as conn:
            conn.execute(update(hks._T).values(rotated_on=TODAY - timedelta(days=ago)))
        assert Container().key_status().banner == stage


def test_a_hosted_sqlite_ledger_still_says_dot_env(tmp_path, monkeypatch) -> None:
    """Pinned here too: no table, no row: the old `.env` banner."""
    monkeypatch.delenv(config.DATABASE_URL_ENV, raising=False)
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", KEY)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "hosted-demo.db")
    DatabaseSession.initialize(tmp_path / "hosted-demo.db")
    try:
        container = Container()
        container.start_hosted_key_state()
        status = container.key_status()
        assert status.banner == "environment" and status.hosted is False
        assert status.due_on is None
    finally:
        engine = DatabaseSession.get_engine()
        if engine is not None:
            engine.dispose()


# ---- the rotation command writes the date -----------------------------------------------------


@pytest.fixture
def rotation_ledger(pg_ledger: URL, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """A ledger at the head, written under key 1, with an old rotation date and two addresses;
    the environment then holds both keys and `FINHIVE_KEY_VERSION=2`, as the job gets them."""
    engine = database_url.create_database_engine(pg_ledger)
    ensure_schema(engine)
    Base.metadata.create_all(
        engine,
        tables=[t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES],
    )
    upgrade_to_head(engine)
    set_active_key_ring(OLD_RING)
    _write_rows(engine)
    long_ago = TODAY - timedelta(days=360)
    assert hks.ensure(engine, today=long_ago, key_version=1)
    hks.set_addresses(engine, [A1, A2], today=long_ago)
    assert hks.claim_stage(engine, stage="due_7", today=TODAY - timedelta(days=7)) is not None
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "2")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", B64_OLD)
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V2", B64_NEW)
    # The job process has no active key ring: it re-encrypts with the ring it was given. Nothing
    # that records the date may need to decrypt the addresses.
    set_active_key_ring(None)
    try:
        yield engine
    finally:
        engine.dispose()


def test_the_rotation_command_moves_the_due_date_to_a_year_from_today(
    rotation_ledger: Engine, capsys
) -> None:
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    out = capsys.readouterr().out
    assert f"next rotation due {TODAY + timedelta(days=365):%Y-%m-%d}" in out
    state = hks.read(rotation_ledger)
    assert (state.rotated_on, state.rotated_key_version) == (TODAY, 2)
    assert state.reminders_sent == ()  # the old due date's reminders do not count for the new one


def test_a_second_run_of_the_command_leaves_the_due_date_alone(
    rotation_ledger: Engine, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    capsys.readouterr()
    with rotation_ledger.begin() as conn:
        conn.execute(update(hks._T).values(rotated_on=TODAY - timedelta(days=3)))
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("0 rows re-encrypted under key version 2") and "next rotation" not in out
    assert hks.read(rotation_ledger).rotated_on == TODAY - timedelta(days=3)


def test_the_stored_addresses_move_to_the_new_key_with_every_other_encrypted_value(
    rotation_ledger: Engine, capsys
) -> None:
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    set_active_key_ring(NEW_ONLY)  # the old key is gone
    assert hks.addresses(rotation_ledger) == (A1, A2)
    with rotation_ledger.connect() as conn:
        version = conn.execute(text("SELECT key_version FROM hosted_key_state")).scalar()
    assert version == 2


# ---- the daily reminder on Postgres -----------------------------------------------------------


class _Mailbox:
    """Takes the confirmation emails (Q203) and keeps the code of each."""

    def __init__(self) -> None:
        self.codes: list[tuple[str, str]] = []

    def send(self, recipients, subject, body) -> int:
        code = re.search(r"^ {4}(\S{8})$", body, re.M).group(1)
        self.codes.extend((address, code) for address in recipients)
        return len(recipients)


class _Fake:
    def __init__(self) -> None:
        self.sent: list[tuple[tuple[str, ...], str]] = []

    def send(self, recipients, subject, body) -> int:
        self.sent.append((tuple(recipients), subject))
        return len(recipients)


def test_two_calls_at_once_send_one_reminder(pg_ledger: URL) -> None:
    import threading

    _seed_and_start()
    engine = _engine()
    hks.set_addresses(engine, [A1], today=TODAY)
    with engine.begin() as conn:
        conn.execute(update(hks._T).values(rotated_on=TODAY - timedelta(days=358)))  # 7 left
    fake = _Fake()
    results: list[str] = []

    def call() -> None:
        results.append(key_reminders.send_due(engine, today=TODAY, sender=fake))

    threads = [threading.Thread(target=call) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results).count("sent") == 1 and len(fake.sent) == 1
    assert set(results) <= {"sent", "already_sent"}


def test_the_container_sends_through_the_sender_it_is_given_and_logs_no_address(
    pg_ledger: URL, caplog: pytest.LogCaptureFixture
) -> None:
    _seed_and_start()
    container = Container()
    mailbox = _Mailbox()
    container.set_key_reminder_addresses([A1, A2], mail_sender=mailbox)
    for address, code in mailbox.codes:
        assert container.confirm_key_reminder(address, code)  # Q203: confirmed first
    with _engine().begin() as conn:
        conn.execute(update(hks._T).values(rotated_on=TODAY - timedelta(days=363)))  # 2 left
    fake = _Fake()
    with caplog.at_level(logging.DEBUG):
        assert container.send_key_reminder(fake) == "sent"
        assert container.send_key_reminder(fake) == "already_sent"
    assert fake.sent == [((A1, A2), fake.sent[0][1])] and "2 days" in fake.sent[0][1]
    assert A1 not in caplog.text and A2 not in caplog.text
