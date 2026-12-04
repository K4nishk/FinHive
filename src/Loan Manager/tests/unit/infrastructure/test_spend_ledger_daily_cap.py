"""Q21: the daily call cap in the shared ledger. A reservation IS one request sent to a
cloud model, so the day's requests are the day's ledger rows, counted under the same
write lock as the monthly reservation. The two-PROCESS proof is
`tests/integration/test_daily_call_cap_two_processes.py`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    SpendCapReachedError,
)
from loan_manager.infrastructure.database.models import (
    Base,
    MetricsEventModel,
    SpendBase,
    SpendLedgerModel,
)
from loan_manager.infrastructure.database.session import configure_sqlite_transactions
from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
    SqlAlchemyMetricsStore,
)
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

NOON_IST = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)
MONTH_CAP = Decimal("5")
ESTIMATE = Decimal("0.01")


@pytest.fixture()
def factory():
    engine = configure_sqlite_transactions(
        create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    )
    Base.metadata.create_all(engine)
    SpendBase.metadata.create_all(engine)  # the spend file's table (Q38)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def _rows(factory) -> int:
    with factory() as session:
        return session.execute(select(func.count()).select_from(SpendLedgerModel)).scalar_one()


def test_the_request_past_the_daily_cap_is_refused_and_leaves_no_row(factory) -> None:
    meter = SqlAlchemySpendMeter(factory, now=Clock(NOON_IST))
    for n in range(3):
        meter.reserve(f"t{n}", ESTIMATE, MONTH_CAP, daily_cap=3)

    with pytest.raises(DailyCapReachedError) as raised:
        meter.reserve("t3", ESTIMATE, MONTH_CAP, daily_cap=3)

    assert raised.value.cap == 3
    assert _rows(factory) == 3  # a refused call is never counted
    assert meter.calls_today() == 3


def test_a_settled_call_still_counts_as_a_request(factory) -> None:
    meter = SqlAlchemySpendMeter(factory, now=Clock(NOON_IST))
    reservation = meter.reserve("t0", ESTIMATE, MONTH_CAP, daily_cap=1)
    meter.settle(reservation, Decimal(0))  # the gateway refused it, and it still counts

    with pytest.raises(DailyCapReachedError):
        meter.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=1)


def test_yesterdays_requests_do_not_count_after_midnight_ist(factory) -> None:
    clock = Clock(datetime(2026, 12, 15, 18, 29, tzinfo=timezone.utc))  # 23:59 IST
    meter = SqlAlchemySpendMeter(factory, now=clock)
    meter.reserve("t0", ESTIMATE, MONTH_CAP, daily_cap=1)
    with pytest.raises(DailyCapReachedError):
        meter.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=1)

    clock.at = datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc)  # 00:00 IST

    assert meter.calls_today() == 0
    meter.reserve("t2", ESTIMATE, MONTH_CAP, daily_cap=1)
    assert meter.calls_today() == 1


def test_the_day_is_the_ist_day_not_the_utc_day(factory) -> None:
    # 00:10 UTC on the 15th is 05:40 IST on the 15th; 23:50 UTC on the 14th is 05:20 IST: same day
    clock = Clock(datetime(2026, 12, 14, 23, 50, tzinfo=timezone.utc))
    meter = SqlAlchemySpendMeter(factory, now=clock)
    meter.reserve("t0", ESTIMATE, MONTH_CAP, daily_cap=2)
    clock.at = clock.at + timedelta(minutes=20)  # now past UTC midnight, still the same IST day

    meter.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=2)

    assert meter.calls_today() == 2
    with pytest.raises(DailyCapReachedError):
        meter.reserve("t2", ESTIMATE, MONTH_CAP, daily_cap=2)


def test_the_monthly_cap_still_refuses_first_and_is_not_a_daily_refusal(factory) -> None:
    meter = SqlAlchemySpendMeter(factory, now=Clock(NOON_IST))
    meter.settle(meter.reserve("t0", Decimal("4.995"), MONTH_CAP, daily_cap=50), Decimal("4.995"))

    with pytest.raises(SpendCapReachedError) as raised:
        meter.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=50)

    assert not isinstance(raised.value, DailyCapReachedError)
    assert _rows(factory) == 1


def test_with_no_daily_cap_given_only_the_month_limits_the_calls(factory) -> None:
    meter = SqlAlchemySpendMeter(factory, now=Clock(NOON_IST))
    for n in range(60):
        meter.reserve(f"t{n}", Decimal("0.001"), MONTH_CAP)

    assert meter.calls_today() == 60


def test_a_cap_hit_is_one_event_holding_a_name_and_a_count_of_one(factory) -> None:
    store = SqlAlchemyMetricsStore(factory, now=lambda: NOON_IST)

    store.record_cap_hit("daily_call_cap")

    with factory() as session:
        (event,) = session.execute(select(MetricsEventModel)).scalars()
    assert (event.kind, event.name, event.outcome) == ("cap_hit", "daily_call_cap", "refused")
    assert event.error_type is None and event.cost_usd is None
    assert (event.prompt_tokens, event.completion_tokens, event.model_calls) == (None, None, None)
