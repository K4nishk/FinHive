"""Wave 2, lane P: per-endpoint metrics through lane I's store (scope item 7)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app
from loan_manager.api.metrics import EndpointStats, endpoint_stats, is_endpoint_event
from loan_manager.api.middleware import endpoint_key
from loan_manager.application.interfaces.metrics import (
    KIND_AGENT_TURN,
    KIND_USE_CASE,
    OUTCOME_ERROR,
    OUTCOME_OK,
    OUTCOME_REFUSED,
    MetricEvent,
)
from loan_manager.container import Container
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import SqlAlchemyMetricsStore

NOW = datetime(2026, 12, 3, 12, 0, 0)


def _event(
    name: str, ms: int, outcome: str = OUTCOME_OK, at: datetime = NOW, kind: str = KIND_USE_CASE
):
    return MetricEvent(at=at, kind=kind, name=name, duration_ms=ms, outcome=outcome)


# ---- the numbers -----------------------------------------------------------------------------


def test_latency_percentiles_per_endpoint():
    events = [_event("GET /api/securities/{ref}", ms) for ms in range(1, 101)]
    (stats,) = endpoint_stats(events, now=NOW)
    assert (stats.latency.p50, stats.latency.p95, stats.latency.p99) == (50, 95, 99)
    assert stats.requests == 100


def test_requests_per_minute_and_the_busiest_minute():
    events = [_event("GET /api/me", 5, at=NOW - timedelta(seconds=s)) for s in (1, 2, 3, 70, 130)]
    (stats,) = endpoint_stats(events, now=NOW, window=timedelta(minutes=5))
    assert stats.requests == 5
    assert stats.requests_per_minute == Decimal("1.0000")
    assert stats.peak_per_minute == 3


def test_the_failure_rate_counts_5xx_over_all_requests_and_4xx_apart():
    events = (
        [_event("GET /api/me", 5)] * 6
        + [_event("GET /api/me", 5, OUTCOME_REFUSED)] * 3  # 4xx: not failures
        + [_event("GET /api/me", 5, OUTCOME_ERROR)]  # 5xx or unhandled
    )
    (stats,) = endpoint_stats(events, now=NOW)
    assert (stats.requests, stats.client_errors, stats.server_errors) == (10, 3, 1)
    assert stats.failure_rate == Decimal("0.1000")


def test_only_endpoint_events_inside_the_window_count():
    events = [
        _event("GET /api/me", 5),
        _event("GET /api/me", 5, at=NOW - timedelta(minutes=30)),  # too old
        _event("CreateSecurity", 5),  # a use case, not an endpoint
        _event("GET /api/me", 5, kind=KIND_AGENT_TURN),
        _event("<unmatched>", 1, OUTCOME_REFUSED),
    ]
    stats = endpoint_stats(events, now=NOW)
    assert [(s.endpoint, s.requests) for s in stats] == [("<unmatched>", 1), ("GET /api/me", 1)]
    assert is_endpoint_event(events[0]) and not is_endpoint_event(events[2])
    assert all(isinstance(s, EndpointStats) for s in stats)


# ---- the middleware --------------------------------------------------------------------------


@pytest.fixture
def ledger():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.upgrade_ledger()
    store = SqlAlchemyMetricsStore(DatabaseSession.get_session)  # synchronous: no wait needed
    yield container, store
    container.shutdown()


def _routes() -> APIRouter:
    router = APIRouter(prefix="/api/_probe")

    @router.get("/securities/{ref}")
    def one(ref: str) -> dict:
        return {}

    @router.get("/boom/{ref}")
    def boom(ref: str) -> dict:
        raise ValueError("Ravi Sharma owes 100000")

    @router.get("/typed")
    def typed(amount: int = 0) -> dict:
        return {}

    @router.get("/stream")
    def stream() -> StreamingResponse:
        def chunks():
            yield b"first chunk"
            raise RuntimeError("Ravi Sharma 100000")

        return StreamingResponse(chunks())

    return router


def _client(store) -> TestClient:
    return TestClient(
        create_app(SimpleNamespace(), extra_routers=(_routes(),), metrics=store),
        raise_server_exceptions=False,
    )


def _recorded(store) -> dict[str, list[str]]:
    seen: dict[str, list[str]] = {}
    for event in store.events_since(datetime(2000, 1, 1)):
        seen.setdefault(event.name, []).append(event.outcome)
    return seen


def test_a_request_is_recorded_under_its_route_template_never_its_raw_path(ledger):
    _, store = ledger
    client = _client(store)
    client.get("/api/_probe/securities/ravi-sharma-100000")
    client.get("/api/_probe/securities/another-name")
    assert _recorded(store) == {"GET /api/_probe/securities/{ref}": ["ok", "ok"]}


def test_outcomes_ok_refused_error_and_unmatched_paths_share_one_key(ledger):
    _, store = ledger
    client = _client(store)
    client.get("/api/_probe/securities/x")  # 200
    client.get("/api/_probe/typed?amount=Ravi")  # 422
    client.post("/api/me")  # 405
    client.get("/api/_probe/boom/x")  # unhandled
    client.get("/api/ravi-sharma/100000")  # 404
    client.get("/another/secret/path")  # 404
    assert _recorded(store) == {
        "GET /api/_probe/securities/{ref}": ["ok"],
        "GET /api/_probe/typed": ["refused"],
        "POST /api/me": ["refused"],
        "GET /api/_probe/boom/{ref}": ["error"],
        "<unmatched>": ["refused", "refused"],
    }


def test_an_unhandled_error_records_its_type_name_only(ledger):
    _, store = ledger
    _client(store).get("/api/_probe/boom/x")
    (event,) = [e for e in store.events_since(datetime(2000, 1, 1)) if e.outcome == "error"]
    assert event.error_type == "ValueError"


def test_an_error_after_the_response_started_is_still_recorded_as_a_failure(ledger):
    _, store = ledger
    _client(store).get("/api/_probe/stream")  # 200 was already sent when the generator broke
    (event,) = [e for e in store.events_since(datetime(2000, 1, 1)) if e.name.endswith("/stream")]
    assert (event.outcome, event.error_type) == ("error", "RuntimeError")


def test_a_made_up_http_verb_cannot_mint_a_metric_key():
    scope = {"method": "RAVI", "route": SimpleNamespace(path_format="/api/me")}
    assert endpoint_key(scope) == "OTHER /api/me"
    assert endpoint_key({"method": "GET"}) == "<unmatched>"


def test_the_ledger_holds_no_name_or_amount_after_a_run(ledger):
    container, store = ledger
    client = _client(store)
    for path in (
        "/api/_probe/securities/Ravi-Sharma",
        "/api/_probe/boom/100000",
        "/api/Ravi/100000",
    ):
        client.get(path)
    store.flush()
    container.shutdown()  # releases the ledger so the raw bytes below are complete
    raw = b"".join(
        p.read_bytes() for p in config.DB_PATH.parent.glob("loans.db*") if p.is_file()
    ).lower()
    for banned in (b"ravi", b"sharma", b"100000"):
        assert banned not in raw


def test_stats_read_back_from_the_store_give_the_failure_rate_per_endpoint(ledger):
    _, store = ledger
    client = _client(store)
    for _ in range(3):
        client.get("/api/_probe/boom/x")
    client.get("/api/_probe/securities/x")
    client.get("/api/_probe/typed?amount=nope")
    by_name = {
        s.endpoint: s
        for s in endpoint_stats(
            store.events_since(datetime(2000, 1, 1)),
            now=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=1),
        )
    }
    boom = by_name["GET /api/_probe/boom/{ref}"]
    assert (boom.requests, boom.server_errors, boom.failure_rate) == (3, 3, Decimal("1.0000"))
    typed = by_name["GET /api/_probe/typed"]
    assert (typed.client_errors, typed.server_errors, typed.failure_rate) == (
        1,
        0,
        Decimal("0.0000"),
    )


def test_a_metrics_fault_never_changes_the_response():
    class Broken:
        def record_use_case(self, *args, **kwargs):
            raise RuntimeError("store is gone: Ravi Sharma")

    # raise_server_exceptions=True: an exception that leaks out of the middleware fails the test
    client = TestClient(create_app(SimpleNamespace(), metrics=Broken()))
    try:
        response = client.get("/api/admin/health")
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"a metrics fault reached the caller as {type(exc).__name__}")
    assert response.status_code == 200
