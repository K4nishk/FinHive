"""PR 109 segfault: the metrics writer commits on the ledger's engine from its own thread, and
an engine disposed under a live commit crashed SQLite on Linux. Shutdown order is the cure:
close and join the writer, THEN dispose the engine; and never dispose if the writer is stuck.
"""

from __future__ import annotations

import threading
from datetime import datetime

import pytest
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
    SqlAlchemyMetricsStore,
)


@pytest.fixture
def container(tmp_path):
    saved = (DatabaseSession._engine, DatabaseSession._SessionLocal)
    DatabaseSession._engine = DatabaseSession._SessionLocal = None
    DatabaseSession.initialize(tmp_path / "shutdown.db")
    box = Container()
    box.upgrade_ledger()
    yield box
    box.shutdown()
    DatabaseSession._engine, DatabaseSession._SessionLocal = saved


def _spy_on_order(monkeypatch, container) -> list[str]:
    order: list[str] = []
    store = container.metrics_store()
    real_close = store.close
    engine = DatabaseSession.get_engine()
    real_dispose = engine.dispose

    def close(*args, **kwargs):
        order.append("close")
        return real_close(*args, **kwargs)

    def dispose(*args, **kwargs):
        order.append("dispose")
        return real_dispose(*args, **kwargs)

    monkeypatch.setattr(store, "close", close)
    monkeypatch.setattr(engine, "dispose", dispose)
    return order


def test_shutdown_closes_the_metrics_writer_before_it_disposes_the_engine(container, monkeypatch):
    container.start_metrics()
    order = _spy_on_order(monkeypatch, container)
    container.shutdown()
    assert order == ["close", "dispose"]


def test_shutdown_stops_the_writer_thread_and_the_use_case_timing(container):
    from loan_manager.application import health_metrics

    container.start_metrics()
    writer = container.metrics_store()._writer
    assert writer.is_alive() and health_metrics._ORIGINALS
    container.shutdown()
    assert not writer.is_alive()
    assert health_metrics._ORIGINALS == {} and health_metrics._sink is None


def test_shutdown_is_safe_twice_and_with_no_store(container):
    container.shutdown()  # no metrics store was ever built
    container.shutdown()
    container.metrics_store()
    container.shutdown()
    container.shutdown()


def test_a_writer_that_will_not_stop_keeps_its_engine_open(container, monkeypatch):
    """A write stuck behind a held lock: the join times out, and the engine must stay as it is."""
    gate = threading.Event()
    real_factory = DatabaseSession.get_session

    def blocked():
        gate.wait(10)
        return real_factory()

    stuck = SqlAlchemyMetricsStore(blocked, background=True)
    container._metrics_store_instance = stuck
    stuck.record_use_case("Slow", 1, "ok")  # the writer is now inside `blocked()`
    real_close = stuck.close
    monkeypatch.setattr(stuck, "close", lambda: real_close(timeout=0.2))
    disposed: list[bool] = []
    engine = DatabaseSession.get_engine()
    real_dispose = engine.dispose
    monkeypatch.setattr(engine, "dispose", lambda *a, **k: disposed.append(True))
    try:
        container.shutdown()
        assert disposed == [], "the engine was disposed under a live writer"
        assert stuck._writer.is_alive()
    finally:
        gate.set()
        assert real_close()  # released: the writer finishes, and closing now succeeds
        monkeypatch.undo()
        real_dispose()


def test_a_write_after_close_is_dropped_and_counted_and_never_runs(container):
    calls: list[int] = []

    def counting():
        calls.append(1)
        return DatabaseSession.get_session()

    store = SqlAlchemyMetricsStore(counting, background=True)
    store.record_use_case("Before", 1, "ok")
    assert store.close()
    ran = len(calls)
    store.record_use_case("After", 1, "ok")
    store.record_use_case("After", 2, "ok")
    assert (store.dropped_count, len(calls)) == (2, ran)
    names = [
        e.name
        for e in SqlAlchemyMetricsStore(DatabaseSession.get_session).events_since(
            datetime(2000, 1, 1)
        )
    ]
    assert names == ["Before"]


def test_close_reports_whether_the_writer_is_gone(container):
    gate = threading.Event()

    def blocked():
        gate.wait(10)
        return DatabaseSession.get_session()

    store = SqlAlchemyMetricsStore(blocked, background=True)
    store.record_use_case("Slow", 1, "ok")
    assert store.close(timeout=0.1) is False
    gate.set()
    assert store.close() is True
    assert SqlAlchemyMetricsStore(DatabaseSession.get_session).close() is True  # no writer at all
