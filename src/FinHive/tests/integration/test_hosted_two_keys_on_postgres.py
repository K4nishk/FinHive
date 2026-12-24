"""The hosted service during a key rotation, on Postgres (lane KEYROT item 2, H-Q31).

The owner's order: deploy with BOTH keys mapped and `FINHIVE_KEY_VERSION` naming the new one, run
the one-off job (`rotate_server_key`), then deploy with the old key unmapped. Between the first
deploy and the job the ledger holds rows under both keys, and the service must read all of them.
A start with only the new key beside a row still under the old one must refuse, whichever row
the key check happens to look at first.

Each test gets a database of its own on the server that `FINHIVE_TEST_POSTGRES_URL` names and
skips when it is unset. The keys are made up for these tests.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app
from finhive_app.api.lifecycle import StartupError
from finhive_app.infrastructure.database.models import SecurityModel
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.security.key_provider import set_active_key_ring
from finhive_app.infrastructure.seed import demo_seed
from finhive_app.tools import rotate_server_key
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from finhive.db.keys import KeyRing
from tests import postgres_support as pg

OLD = base64.b64encode(b"\x61" * 32).decode()
NEW = base64.b64encode(b"\x62" * 32).decode()


@pytest.fixture
def old_key_ledger(monkeypatch: pytest.MonkeyPatch) -> Iterator[URL]:
    """A hosted ledger seeded under key version 1 (the old key), then the environment of the
    first deploy of a rotation is NOT set yet: only the old key is mapped."""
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
        monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", OLD)
        try:
            assert demo_seed.main([]) == 0  # the demo ledger, encrypted under key 1
            yield url
        finally:
            engine = DatabaseSession.get_engine()
            if engine is not None:
                engine.dispose()


def _map_both_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V2", NEW)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "2")


def _new_key_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FINHIVE_MASTER_KEY_V1")
    monkeypatch.setenv("FINHIVE_MASTER_KEY_V2", NEW)
    monkeypatch.setenv("FINHIVE_KEY_VERSION", "2")


def _start() -> None:
    with TestClient(create_app()):
        pass


def _versions() -> list[int]:
    """Every security's key_version, reading each one through the ORM (so each value decrypts)."""
    with Session(DatabaseSession.get_engine()) as s:
        securities = s.query(SecurityModel).order_by(SecurityModel.id).all()
        assert securities and all(
            security.borrower_name and security.amount >= 0 for security in securities
        )
        return [security.key_version for security in securities]


def _add_a_security_under_the_current_key() -> None:
    """What the service does in the window: a write, under the current (new) key."""
    now = datetime(2026, 12, 18, 9, 0)
    with Session(DatabaseSession.get_engine()) as s:
        s.add(
            SecurityModel(
                reference_id="2026_12_9999",
                borrower_name="window borrower",
                borrower_group="window group",
                depositor_name="window depositor",
                depositor_group="window dep group",
                amount=1000,
                giving_date=date(2026, 12, 18),
                status="Active",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        s.commit()


def test_a_start_with_both_keys_reads_rows_under_either(
    old_key_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    _map_both_keys(monkeypatch)
    with TestClient(create_app()):
        before = _versions()
        assert set(before) == {1}  # the seeded rows are still under the old key, and they read
        _add_a_security_under_the_current_key()
        assert sorted(set(_versions())) == [1, 2]  # old rows and the new row, all readable


def test_the_job_then_moves_only_what_is_left_and_the_old_key_can_go(
    old_key_ledger: URL, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _map_both_keys(monkeypatch)
    with TestClient(create_app()):
        _add_a_security_under_the_current_key()
    capsys.readouterr()
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    assert "rows re-encrypted under key version 2" in capsys.readouterr().out
    _new_key_only(monkeypatch)  # the deploy that unmaps the old key
    with TestClient(create_app()):
        assert set(_versions()) == {2}


def test_the_old_key_can_go_when_the_service_ran_before_the_rotation(
    old_key_ledger: URL, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The real order: the service has run under key 1, so `hosted_key_state` has its row. That row
    holds no encrypted value until the owner saves a reminder address, and its `key_version` used
    to stay on 1: the deploy without the old key then refused to start (found by the e2e run)."""
    _start()
    _map_both_keys(monkeypatch)
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    first = capsys.readouterr().out
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    assert not first.startswith("0 rows") and capsys.readouterr().out.startswith("0 rows")
    _new_key_only(monkeypatch)
    with TestClient(create_app()):
        assert set(_versions()) == {2}


def test_a_start_with_only_the_new_key_beside_rows_under_the_old_one_refuses(
    old_key_ledger: URL, monkeypatch: pytest.MonkeyPatch
) -> None:
    _new_key_only(monkeypatch)
    with pytest.raises(StartupError) as refused:
        _start()
    assert "encryption key is not usable" in str(refused.value)


def test_a_start_with_only_the_new_key_refuses_when_one_old_row_remains_among_new_ones(
    old_key_ledger: URL, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The check used to read ONE stored value. With rows under both keys it could land on a row
    under the new key and let the start through, and the first request for the old row failed.
    Here the job has moved every row, then one more row lands under the old key (a writer that
    still held it): the first row stored is under the new key, the last is not."""
    _map_both_keys(monkeypatch)
    assert rotate_server_key.main(["--backup-confirmed"]) == 0
    capsys.readouterr()
    set_active_key_ring(KeyRing(current_version=1, masters={1: base64.b64decode(OLD)}))
    _add_a_security_under_the_current_key()  # stamped key_version 1: the active ring is the old one
    _new_key_only(monkeypatch)  # the old key unmapped, but one old row is left
    with pytest.raises(StartupError) as refused:
        _start()
    assert "encryption key is not usable" in str(refused.value)
