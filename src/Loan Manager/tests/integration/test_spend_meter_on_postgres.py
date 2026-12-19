"""T5, T10: the daily model-call count lives in the server database, not in a file.

A hosted container's disk is lost at each restart. With the count in `finhive.spend_ledger` a
restart does not reset the cap, two instances cannot both take the last call, and the desktop
(SQLite) keeps its spend file. Each test gets a database of its own on the server
`FINHIVE_TEST_POSTGRES_URL` names, and skips when it is unset. Two real interpreters race in
`test_two_processes_*`; nothing is mocked.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import loan_manager.infrastructure.auth.models  # noqa: F401 - registers memberships, refresh_tokens
import pytest
from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    SpendLedgerUnavailableError,
)
from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
from loan_manager.infrastructure.database.database_url import create_database_engine
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.schema import ensure_schema
from loan_manager.infrastructure.database.session import ALEMBIC_ONLY_TABLES
from loan_manager.infrastructure.llm.settings import RouterSettings, default_routes
from loan_manager.infrastructure.llm.spend_store import (
    DatabaseSpendMeter,
    KeyedSpendMeter,
    spend_meter_for,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine

from tests import postgres_support as pg

APP_ROOT = Path(__file__).resolve().parents[2]  # src/Loan Manager
CHILD = Path(__file__).with_name("_pg_spend_child.py")
NOON_IST = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)
KEY = "sk-test-key-for-postgres-meter"
ESTIMATE, MONTH_CAP = Decimal("0.0001"), Decimal("5")


@pytest.fixture
def pg_url() -> Iterator[URL]:
    server = pg.server_url_for_tests()
    if server is None:
        pytest.skip("needs FINHIVE_TEST_POSTGRES_URL (a local throwaway Postgres server)")
    with pg.throwaway_database(server) as url:
        engine = create_database_engine(url)
        try:
            ensure_schema(engine)
            Base.metadata.create_all(
                engine,
                tables=[
                    t for t in Base.metadata.sorted_tables if t.name not in ALEMBIC_ONLY_TABLES
                ],
            )
            upgrade_to_head(engine)
        finally:
            engine.dispose()
        yield url


@pytest.fixture
def pg_engine(pg_url: URL) -> Iterator[Engine]:
    engine = create_database_engine(pg_url)
    try:
        yield engine
    finally:
        engine.dispose()


def meter_on(engine: Engine, key: str | None = KEY) -> DatabaseSpendMeter:
    return DatabaseSpendMeter(lambda: key, engine, now=lambda: NOON_IST)


def run_child(pg_url: URL, daily_cap: int, most: int, ready: str = "-", go: str = "-"):
    env = {
        **os.environ,
        "PYTHONPATH": str(APP_ROOT),
        "FINHIVE_DATABASE_URL": pg_url.render_as_string(hide_password=False),
    }
    return subprocess.Popen(  # noqa: S603 - our own interpreter and test script
        [sys.executable, str(CHILD), ready, go, str(daily_cap), str(most)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def finish(proc: subprocess.Popen) -> dict[str, int]:
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    return json.loads(out.strip().splitlines()[-1])


def test_the_count_survives_a_new_process(pg_url: URL, pg_engine: Engine) -> None:
    meter = meter_on(pg_engine)
    for n in range(3):
        meter.reserve(f"turn{n}", ESTIMATE, MONTH_CAP, daily_cap=50)

    first = finish(run_child(pg_url, daily_cap=50, most=2))

    assert first["counted_at_start"] == 3  # the new process found the count, it did not reset
    assert meter.calls_today(strict=True) == 5


def test_a_restart_does_not_reset_the_daily_cap(pg_url: URL, pg_engine: Engine) -> None:
    before_restart = finish(run_child(pg_url, daily_cap=4, most=10))
    after_restart = finish(run_child(pg_url, daily_cap=4, most=10))

    assert before_restart["granted"] == 4
    assert after_restart["counted_at_start"] == 4
    assert after_restart["granted"] == 0  # the cap held across the restart
    assert meter_on(pg_engine).calls_today(strict=True) == 4


def test_the_cap_refuses_at_the_limit_and_leaves_no_row(pg_engine: Engine) -> None:
    meter = meter_on(pg_engine)
    for n in range(2):
        meter.reserve(f"turn{n}", ESTIMATE, MONTH_CAP, daily_cap=2)
    with pytest.raises(DailyCapReachedError):
        meter.reserve("turn2", ESTIMATE, MONTH_CAP, daily_cap=2)
    assert meter.calls_today(strict=True) == 2


def test_two_concurrent_increments_both_count(pg_engine: Engine) -> None:
    meter = meter_on(pg_engine)
    gate = threading.Barrier(2)
    errors: list[str] = []

    def one(n: int) -> None:
        try:
            gate.wait(10)
            meter.reserve(f"turn{n}", ESTIMATE, MONTH_CAP, daily_cap=50)
        except Exception as exc:  # noqa: BLE001 - a test thread: record the type, never raise
            errors.append(type(exc).__name__)

    threads = [threading.Thread(target=one, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert errors == []
    assert meter.calls_today(strict=True) == 2


def test_two_processes_together_make_exactly_the_cap_and_not_one_more(
    pg_url: URL, pg_engine: Engine, tmp_path: Path
) -> None:
    go = tmp_path / "go"
    children = [
        (tmp_path / f"ready{n}", run_child(pg_url, 30, 90, str(tmp_path / f"ready{n}"), str(go)))
        for n in range(2)
    ]
    deadline = time.time() + 60
    while not all(ready.exists() for ready, _ in children):
        assert time.time() < deadline, "a child never became ready"
        time.sleep(0.01)
    go.write_text("go")
    results = [finish(proc) for _, proc in children]

    assert sum(r["errors"] for r in results) == 0  # nobody was turned away by a lock fault
    assert sum(r["granted"] for r in results) == 30
    assert meter_on(pg_engine).calls_today(strict=True) == 30


def test_the_count_is_one_for_the_database_whatever_the_key(pg_engine: Engine) -> None:
    meter_on(pg_engine, "sk-first-key").reserve("a", ESTIMATE, MONTH_CAP, daily_cap=1)
    with pytest.raises(DailyCapReachedError):
        meter_on(pg_engine, "sk-second-key").reserve("b", ESTIMATE, MONTH_CAP, daily_cap=1)


def test_with_no_key_nothing_is_reserved(pg_engine: Engine) -> None:
    meter = meter_on(pg_engine, key=None)
    with pytest.raises(SpendLedgerUnavailableError):
        meter.reserve("a", ESTIMATE, MONTH_CAP, daily_cap=50)
    assert meter.calls_today() == 0


def test_settling_a_call_records_its_cost_in_the_month(pg_engine: Engine) -> None:
    meter = meter_on(pg_engine)
    reservation = meter.reserve("a", Decimal("0.5"), MONTH_CAP, daily_cap=50)
    meter.settle(reservation, Decimal("0.25"))
    assert meter.month_to_date_usd() == Decimal("0.25")


def test_the_meter_for_a_postgres_engine_counts_in_the_database(
    pg_engine: Engine, tmp_path: Path
) -> None:
    settings = RouterSettings(routes=default_routes())
    meter = spend_meter_for(settings, pg_engine, directory=lambda: tmp_path / "spend")
    assert isinstance(meter, DatabaseSpendMeter)
    meter.close()
    assert not (tmp_path / "spend").exists()  # no spend file is made
    with pg_engine.connect() as conn:  # and the engine still works: it is the ledger's own
        assert conn.execute(text("SELECT 1")).scalar() == 1


def test_the_meter_for_a_sqlite_engine_is_still_the_spend_file_meter(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    try:
        meter = spend_meter_for(
            RouterSettings(routes=default_routes()), engine, directory=lambda: tmp_path / "spend"
        )
        assert type(meter) is KeyedSpendMeter
        assert spend_meter_for(RouterSettings(routes=default_routes()), None).__class__ is (
            KeyedSpendMeter
        )
    finally:
        engine.dispose()


def test_the_spend_table_is_in_finhive_and_has_rls_on(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT n.nspname, c.relrowsecurity FROM pg_class c"
                " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relname = 'spend_ledger'"
            )
        ).all()
    assert [(schema, bool(on)) for schema, on in row] == [("finhive", True)]


# ---- Q204 / C3 N5: each person's own share, counted in the same lock as the total -------------


def test_a_person_at_their_share_is_refused_on_the_server_ledger_and_another_still_asks(
    pg_engine: Engine,
) -> None:
    from loan_manager.application.agent.llm_router import PersonDailyCapReachedError, PersonLimit

    meter = meter_on(pg_engine)
    ann, ben = PersonLimit("ann", 2), PersonLimit("ben", 2)
    for n in range(2):
        meter.reserve(f"turn{n}", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)

    with pytest.raises(PersonDailyCapReachedError):
        meter.reserve("turn2", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)
    meter.reserve("turn3", ESTIMATE, MONTH_CAP, daily_cap=50, person=ben)

    assert meter.calls_today(strict=True) == 3  # the refused call left no row
    with pg_engine.connect() as conn:
        rows = conn.execute(
            text("SELECT asked_by, count(*) FROM finhive.ask_usage GROUP BY asked_by")
        ).all()
        usage_ids = set(conn.execute(text("SELECT id FROM finhive.ask_usage")).scalars())
        ledger_ids = set(conn.execute(text("SELECT id FROM finhive.spend_ledger")).scalars())
    assert sorted(rows) == [("ann", 2), ("ben", 1)]
    assert usage_ids == ledger_ids  # one usage row per reservation: written together


def test_the_total_still_caps_everyone_on_the_server_ledger(pg_engine: Engine) -> None:
    from loan_manager.application.agent.llm_router import PersonDailyCapReachedError, PersonLimit

    meter = meter_on(pg_engine)
    meter.reserve("a", ESTIMATE, MONTH_CAP, daily_cap=2, person=PersonLimit("ann", 20))
    meter.reserve("b", ESTIMATE, MONTH_CAP, daily_cap=2, person=PersonLimit("ben", 20))

    with pytest.raises(DailyCapReachedError) as refused:
        meter.reserve("c", ESTIMATE, MONTH_CAP, daily_cap=2, person=PersonLimit("cy", 20))
    assert not isinstance(refused.value, PersonDailyCapReachedError)


def test_a_persons_count_survives_a_restart_and_starts_again_at_midnight_ist(
    pg_engine: Engine,
) -> None:
    from loan_manager.application.agent.llm_router import PersonDailyCapReachedError, PersonLimit

    ann = PersonLimit("ann", 1)
    meter_on(pg_engine).reserve("a", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)

    fresh = meter_on(pg_engine)  # a new process: no memory of its own
    with pytest.raises(PersonDailyCapReachedError):
        fresh.reserve("b", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)

    tomorrow = DatabaseSpendMeter(
        lambda: KEY, pg_engine, now=lambda: datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)
    )
    tomorrow.reserve("c", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)


def test_two_people_asking_at_once_each_get_exactly_their_share(pg_engine: Engine) -> None:
    from loan_manager.application.agent.llm_router import PersonDailyCapReachedError, PersonLimit

    meter = meter_on(pg_engine)
    granted: dict[str, int] = {"ann": 0, "ben": 0}
    lock = threading.Lock()
    start = threading.Barrier(4)

    def one(who: str) -> None:
        start.wait(10)
        for n in range(5):
            try:
                meter.reserve(f"{who}{n}", ESTIMATE, MONTH_CAP, daily_cap=50,
                              person=PersonLimit(who, 3))
            except PersonDailyCapReachedError:
                continue
            with lock:
                granted[who] += 1

    threads = [threading.Thread(target=one, args=(who,)) for who in ("ann", "ann", "ben", "ben")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert granted == {"ann": 3, "ben": 3}  # two threads per person, never one over


def test_the_spend_file_meter_ignores_a_person_and_is_unchanged(tmp_path: Path) -> None:
    from loan_manager.application.agent.llm_router import PersonLimit

    meter = spend_meter_for(
        RouterSettings(routes=default_routes()),
        create_engine(f"sqlite:///{tmp_path / 'ledger.db'}"),
        environ={"OPENROUTER_API_KEY": KEY},
        directory=lambda: tmp_path / "spend",
        now=lambda: NOON_IST,
    )
    ann = PersonLimit("ann", 1)
    for n in range(3):  # the file counts the total only: no per-person column, no refusal
        meter.reserve(f"t{n}", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)
    assert meter.calls_today(strict=True) == 3
    meter.close()
