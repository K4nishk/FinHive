"""Lane I: Container.start_metrics wires the ledger, the timer and the turn
recorder; get_health_snapshot reads them back."""

from __future__ import annotations

import pytest
from loan_manager.application.health_metrics import TurnMetricsRecorder, uninstall_use_case_timing
from loan_manager.application.use_cases.loans.get_loans import GetAllLoans
from loan_manager.container import Container
from loan_manager.infrastructure.database.models import MetricsEventModel
from loan_manager.infrastructure.database.session import DatabaseSession


@pytest.fixture
def container(tmp_path):
    saved = (DatabaseSession._engine, DatabaseSession._SessionLocal)
    DatabaseSession._engine = DatabaseSession._SessionLocal = None
    DatabaseSession.initialize(tmp_path / "m.db")
    c = Container()
    yield c
    uninstall_use_case_timing()
    DatabaseSession.get_engine().dispose()
    DatabaseSession._engine, DatabaseSession._SessionLocal = saved


def test_start_metrics_times_use_cases_and_wraps_the_turn_recorder(container) -> None:
    container.start_metrics()
    assert isinstance(container.turn_recorder, TurnMetricsRecorder)
    GetAllLoans(container.get_uow).execute()
    with DatabaseSession.get_session() as s:
        (e,) = s.query(MetricsEventModel).all()
    assert (e.kind, e.name, e.outcome) == ("use_case", "GetAllLoans", "ok")


def test_start_metrics_twice_wraps_once(container) -> None:
    container.start_metrics()
    first = container.turn_recorder
    container.start_metrics()
    assert container.turn_recorder is first


def test_health_snapshot_renders_on_an_empty_ledger(container) -> None:
    container.start_metrics()
    snap = container.get_health_snapshot().execute()
    assert snap.use_cases == () and snap.agent.turns == 0 and snap.cost.cap > 0


def test_a_metrics_fault_does_not_stop_the_app(container, monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        "loan_manager.infrastructure.alembic_migrations.upgrade_to_head",
        lambda engine: (_ for _ in ()).throw(RuntimeError("Anil Kumar")),
    )
    container.start_metrics()
    assert "RuntimeError" in caplog.text and "Anil" not in caplog.text
