"""Lane H-FIX1, slice 4 (H1 threat model T12): demo data only until the go-live gate.

The demo seed marks its ledger (`demo_marker`). In hosted mode the service refuses to start on a
ledger without the mark, unless `FINHIVE_GO_LIVE=1`. Outside hosted mode nothing is checked.
The tests mark a ledger by hand where they need only a mark: seeding the 27 demo securities would
encrypt them under the suite's own key, which a started service does not use.
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import lifecycle
from loan_manager.api.app import create_app
from loan_manager.api.lifecycle import StartupError
from loan_manager.container import Container
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import DatabaseSession, create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.seed.demo_fixture import FIXTURE_TODAY
from loan_manager.infrastructure.seed.demo_marker import (
    DEMO_MARKER_KEY,
    is_demo_ledger,
    mark_demo_ledger,
)
from loan_manager.infrastructure.seed.demo_seed import seed
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def env(monkeypatch):
    for name in (config.HOSTED_ENV, config.GO_LIVE_ENV, config.AUTH_PROVIDER_ENV):
        monkeypatch.delenv(name, raising=False)

    def set_up(*, hosted: bool, go_live: bool = False) -> None:
        if hosted:
            # hosted mode takes its master key from the environment (STACK-FIX 2)
            monkeypatch.setenv("FINHIVE_KEY_VERSION", "1")
            monkeypatch.setenv("FINHIVE_MASTER_KEY_V1", base64.b64encode(b"\x42" * 32).decode())
            monkeypatch.setenv(config.HOSTED_ENV, "1")
            # a hosted start needs its hosts and its proxy key (review B1, S1)
            monkeypatch.setenv(config.ALLOWED_HOSTS_ENV, "testserver")
            monkeypatch.setenv(config.PROXY_KEY_ENV, "k" * 20)
        if go_live:
            monkeypatch.setenv(config.GO_LIVE_ENV, "1")
            # go-live signs in with Supabase only (Q201); built, never called, here
            monkeypatch.setenv(config.AUTH_PROVIDER_ENV, "supabase")
            monkeypatch.setenv(config.SUPABASE_URL_ENV, "https://project.supabase.test")
            monkeypatch.setenv(config.SUPABASE_ANON_KEY_ENV, "anon-fake-key-value")

    return set_up


def _mark_ledger() -> None:
    """Initialise the ledger the service will open, and put the demo mark on it."""
    DatabaseSession.initialize(config.DB_PATH)
    session = DatabaseSession.get_session()  # the ledger's own engine: SQLite or Postgres
    try:
        uow = SqlAlchemyUnitOfWork(session)
        mark_demo_ledger(uow.security_meta)
        uow.commit()
    finally:
        session.close()


def _start() -> None:
    with TestClient(create_app()):
        pass


def test_a_demo_ledger_starts_in_hosted_mode(env):
    env(hosted=True)
    _mark_ledger()
    _start()  # does not raise


def test_a_ledger_with_no_demo_mark_refuses_to_start_with_a_plain_message(env, monkeypatch):
    env(hosted=True)
    upgraded: list[int] = []
    monkeypatch.setattr(Container, "upgrade_ledger", lambda self: upgraded.append(1))
    with pytest.raises(StartupError) as refused:
        _start()
    assert str(refused.value) == lifecycle.NOT_DEMO_STEP
    assert "demo" in str(refused.value) and "FINHIVE_GO_LIVE" in str(refused.value)
    assert upgraded == []  # refused before anything upgraded or wrote the ledger


def test_the_go_live_setting_lets_a_ledger_with_no_mark_start(env):
    env(hosted=True, go_live=True)
    _start()  # a fresh ledger, no mark: does not raise


def test_the_go_live_setting_alone_does_nothing_outside_hosted_mode(env):
    env(hosted=False, go_live=True)
    assert config.go_live() is False
    _start()


def test_outside_hosted_mode_a_ledger_with_no_mark_starts_as_always(env):
    env(hosted=False)
    _start()  # the desktop and FinHive Web: nothing is checked


def test_the_demo_seed_marks_its_ledger(tmp_path):
    engine = create_sqlite_engine(tmp_path / "demo.db")
    try:
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        seed(factory, today=FIXTURE_TODAY)
        uow = SqlAlchemyUnitOfWork(factory())
        assert is_demo_ledger(uow.security_meta)
        assert uow.security_meta.get_last_order(DEMO_MARKER_KEY) == 1
    finally:
        engine.dispose()


def test_a_ledger_nobody_seeded_has_no_mark(tmp_path):
    engine = create_sqlite_engine(tmp_path / "real.db")
    try:
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        assert is_demo_ledger(SqlAlchemyUnitOfWork(factory()).security_meta) is False
    finally:
        engine.dispose()


def test_the_mark_cannot_be_mistaken_for_a_month():
    from loan_manager.domain.services.reference_id_service import ReferenceIdService

    assert len(DEMO_MARKER_KEY) <= 7  # the column is String(7)
    assert ReferenceIdService.year_month_key(2026, 9) != DEMO_MARKER_KEY
    assert not DEMO_MARKER_KEY[:4].isdigit()


@pytest.mark.parametrize(
    ("env_values", "expected"),
    [
        ({}, False),
        ({"FINHIVE_GO_LIVE": "1"}, False),  # hosted mode off
        ({"FINHIVE_HOSTED": "1"}, False),
        ({"FINHIVE_HOSTED": "1", "FINHIVE_GO_LIVE": "true"}, False),
        ({"FINHIVE_HOSTED": "1", "FINHIVE_GO_LIVE": "1"}, True),
    ],
)
def test_the_go_live_setting(env_values, expected):
    assert config.go_live(env_values) is expected
