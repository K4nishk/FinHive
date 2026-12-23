"""Lane I: Container.start_metrics wires the ledger, the timer and the turn
recorder; get_health_snapshot reads them back."""

from __future__ import annotations

import pytest
from loan_manager.application.health_metrics import TurnMetricsRecorder
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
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
    c.shutdown()  # closes the metrics writer, uninstalls the timing, THEN disposes the engine
    DatabaseSession._engine, DatabaseSession._SessionLocal = saved


def test_start_metrics_times_use_cases_and_wraps_the_turn_recorder(container) -> None:
    container.upgrade_ledger()
    container.start_metrics()
    assert isinstance(container.turn_recorder, TurnMetricsRecorder)
    GetAllSecurities(container.get_uow).execute()
    container.metrics_store().flush()
    with DatabaseSession.get_session() as s:
        (e,) = s.query(MetricsEventModel).all()
    assert (e.kind, e.name, e.outcome) == ("use_case", "GetAllSecurities", "ok")


def test_start_metrics_twice_wraps_once(container) -> None:
    container.upgrade_ledger()
    container.start_metrics()
    first = container.turn_recorder
    container.upgrade_ledger()
    container.start_metrics()
    assert container.turn_recorder is first


def test_health_snapshot_renders_on_an_empty_ledger(container) -> None:
    container.upgrade_ledger()
    container.start_metrics()
    snap = container.get_health_snapshot().execute()
    assert snap.use_cases == () and snap.agent.turns == 0 and snap.cost.cap > 0


def test_a_metrics_fault_in_start_metrics_does_not_stop_the_app(
    container, monkeypatch, caplog
) -> None:
    container.upgrade_ledger()
    monkeypatch.setattr(
        "loan_manager.infrastructure.repositories.sqlalchemy_metrics_store."
        "SqlAlchemyMetricsStore.prune",
        lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("Anil Kumar")),
    )
    container.start_metrics()
    assert "RuntimeError" in caplog.text and "Anil" not in caplog.text


def test_upgrade_ledger_raises_instead_of_swallowing(container, monkeypatch) -> None:
    monkeypatch.setattr(
        "loan_manager.infrastructure.alembic_migrations.upgrade_to_head",
        lambda engine: (_ for _ in ()).throw(RuntimeError("locked")),
    )
    with pytest.raises(RuntimeError):
        container.upgrade_ledger()


def test_initialize_leaves_the_metrics_tables_to_alembic(container) -> None:
    from sqlalchemy import inspect

    engine = DatabaseSession.get_engine()
    assert not {"metrics_events", "metrics_daily"} & set(inspect(engine).get_table_names())
    container.upgrade_ledger()
    assert {"metrics_events", "metrics_daily"} <= set(inspect(engine).get_table_names())
