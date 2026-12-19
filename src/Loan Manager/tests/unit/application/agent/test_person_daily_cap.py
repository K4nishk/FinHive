"""Q204 (C3 N5): each person has their own daily share of the model calls, inside the deployment's
total. One person at their share is refused while another still asks; the total still caps all.
The in-process ledger here; the server ledger's own counting is tested on Postgres
(tests/integration/test_person_daily_cap_on_postgres.py).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from loan_manager import config
from loan_manager.application.agent.llm_router import (
    DailyCapReachedError,
    InProcessLedger,
    ModelRoute,
    NoSpendMeter,
    PersonDailyCapReachedError,
    PersonLimit,
    RouteTier,
    RoutingLLM,
)

from .test_llm_router import ESTIMATOR, MSGS, Gate, Port

NOON_IST = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)
NEXT_DAY = datetime(2026, 12, 16, 6, 30, tzinfo=timezone.utc)
ESTIMATE, MONTH_CAP = Decimal("0.0001"), Decimal("5")


def ledger(now=lambda: NOON_IST) -> InProcessLedger:
    return InProcessLedger(NoSpendMeter(), now=now)


def test_a_person_at_their_share_is_refused_while_another_person_still_asks() -> None:
    books = ledger()
    ann, ben = PersonLimit("ann", 2), PersonLimit("ben", 2)
    for n in range(2):
        books.reserve(f"t{n}", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)

    with pytest.raises(PersonDailyCapReachedError):
        books.reserve("t2", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)

    books.reserve("t3", ESTIMATE, MONTH_CAP, daily_cap=50, person=ben)  # not Ann's problem


def test_a_refused_call_is_not_counted_for_anyone() -> None:
    books = ledger()
    ann = PersonLimit("ann", 1)
    books.reserve("t0", ESTIMATE, MONTH_CAP, daily_cap=3, person=ann)
    for _ in range(3):
        with pytest.raises(PersonDailyCapReachedError):
            books.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=3, person=ann)

    # the total has used 1 of 3: two more people may still ask
    books.reserve("t2", ESTIMATE, MONTH_CAP, daily_cap=3, person=PersonLimit("ben", 5))
    books.reserve("t3", ESTIMATE, MONTH_CAP, daily_cap=3, person=PersonLimit("cy", 5))


def test_the_deployments_total_still_caps_everyone_together() -> None:
    books = ledger()
    books.reserve("t0", ESTIMATE, MONTH_CAP, daily_cap=2, person=PersonLimit("ann", 20))
    books.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=2, person=PersonLimit("ben", 20))

    with pytest.raises(DailyCapReachedError) as refused:
        books.reserve("t2", ESTIMATE, MONTH_CAP, daily_cap=2, person=PersonLimit("cy", 20))

    assert not isinstance(refused.value, PersonDailyCapReachedError)  # the TOTAL, not Cy's share


def test_a_person_is_counted_for_the_ist_day_and_starts_again_at_midnight() -> None:
    clock = [NOON_IST]
    books = ledger(now=lambda: clock[0])
    ann = PersonLimit("ann", 1)
    books.reserve("t0", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)
    with pytest.raises(PersonDailyCapReachedError):
        books.reserve("t1", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)

    clock[0] = NEXT_DAY

    books.reserve("t2", ESTIMATE, MONTH_CAP, daily_cap=50, person=ann)


def test_a_call_with_no_person_is_counted_in_the_total_only() -> None:
    books = ledger()
    for n in range(3):
        books.reserve(f"t{n}", ESTIMATE, MONTH_CAP, daily_cap=50)  # the desktop: as ever
    books.reserve("t3", ESTIMATE, MONTH_CAP, daily_cap=50, person=PersonLimit("ann", 1))


# ---- through the router: the view of a turn carries the person ----------------------------------


def routed_for(person: PersonLimit | None, ledger_: InProcessLedger) -> RoutingLLM:
    routes = [ModelRoute("luna", RouteTier.PRIMARY, "openai/gpt-6-luna", Port("openai/gpt-6-luna"))]
    router = RoutingLLM(routes, cost_estimator=ESTIMATOR, meter=ledger_, daily_call_cap=50)
    return router.with_gate(Gate(), person=person)


def test_the_router_counts_each_call_for_the_person_of_its_view_and_names_whose_limit_it_hit() -> None:
    books = ledger()
    ann = routed_for(PersonLimit("ann", 2), books)
    ann.complete(MSGS)
    ann.complete(MSGS)

    with pytest.raises(PersonDailyCapReachedError):
        ann.complete(MSGS)

    assert ann.daily_cap_scope == "person"
    assert routed_for(PersonLimit("ben", 2), books).complete(MSGS).route == "luna"


def test_a_view_with_no_person_does_not_count_per_person() -> None:
    books = ledger()
    anyone = routed_for(None, books)
    for _ in range(5):
        anyone.complete(MSGS)
    assert anyone.daily_cap_scope is None


# ---- the setting ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "cap"),
    [(None, 20), ("", 20), ("5", 5), ("1000", 1000), ("0", 20), ("1001", 20), ("ten", 20),
     ("12.5", 20), ("-3", 20), ("²", 20)],
)
def test_the_person_cap_setting_is_a_whole_number_from_1_to_1000_else_20_in_hosted_mode(raw, cap):
    env = {config.HOSTED_ENV: "1"}
    if raw is not None:
        env[config.ASK_PERSON_DAILY_CALL_CAP_ENV] = raw
    assert config.ask_person_daily_call_cap(env) == cap


def test_outside_hosted_mode_there_is_no_person_cap() -> None:
    assert config.ask_person_daily_call_cap({config.ASK_PERSON_DAILY_CALL_CAP_ENV: "5"}) is None
    assert config.ask_person_daily_call_cap({}) is None
