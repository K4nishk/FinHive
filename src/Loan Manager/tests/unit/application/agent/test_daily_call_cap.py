"""Q21: the daily call cap. Every request sent to a cloud model counts one against
`llm.daily_call_cap` (default 50), before it is sent; the day resets at midnight IST;
a local route is never counted; a refusal sends nothing and ends the turn with its own
outcome. Recorded fakes only: nothing here opens a socket or needs a key.

The shared-ledger half (two processes, the exact count) is
`tests/unit/infrastructure/test_spend_ledger_daily_cap.py` and
`tests/integration/test_daily_call_cap_two_processes.py`.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from loan_manager.application.agent.llm_port import (
    Completion,
    LLMConfigError,
    LLMTimeoutError,
    Usage,
)
from loan_manager.application.agent.llm_router import (
    DEFAULT_DAILY_CALL_CAP,
    DailyCapReachedError,
    FlatRateEstimator,
    ModelRoute,
    NoSpendMeter,
    RouteTier,
    RoutingLLM,
    SpendCapReachedError,
    ist_day_window_utc,
)
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.infrastructure.llm.settings import RouterSettings, load_router_settings

from .test_run_agent_turn import _ctx_call, _rec, make_rig
from .test_turn_graph import fake, router_of

MSGS = [{"role": "user", "content": "hello"}]
NOON_IST = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)  # 12:00 IST


class Port:
    def __init__(self, model: str = "m", raises: Exception | None = None) -> None:
        self.model = model
        self.raises = raises
        self.sent = 0

    def complete(self, messages, tools=None) -> Completion:
        self.sent += 1
        if self.raises is not None:
            raise self.raises
        usage = Usage(10, 2, 1.0, Decimal("0.000001"), None)
        return Completion("ok", (), "stop", self.model, usage)


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def _cloud(port: Port, name: str = "luna", tier: RouteTier = RouteTier.PRIMARY) -> ModelRoute:
    return ModelRoute(name, tier, port.model, port)


def _router(routes, cap: int = 3, clock: Clock | None = None, **kw: Any) -> RoutingLLM:
    return RoutingLLM(
        routes,
        cost_estimator=FlatRateEstimator(),
        meter=NoSpendMeter(),
        daily_call_cap=cap,
        now=clock or Clock(NOON_IST),
        **kw,
    )


def test_the_default_daily_cap_is_fifty_and_the_router_has_it_without_being_told() -> None:
    assert DEFAULT_DAILY_CALL_CAP == 50
    router = RoutingLLM(
        [_cloud(Port())], cost_estimator=FlatRateEstimator(), meter=NoSpendMeter()
    )
    assert router.daily_call_cap == 50


def test_the_request_past_the_cap_is_refused_and_never_sent() -> None:
    port = Port()
    router = _router([_cloud(port)], cap=3)
    for _ in range(3):
        router.complete(MSGS)

    with pytest.raises(DailyCapReachedError):
        router.complete(MSGS)

    assert port.sent == 3  # the fourth went nowhere


def test_the_daily_refusal_is_a_kind_of_spend_cap_refusal_carrying_the_cap() -> None:
    router = _router([_cloud(Port())], cap=1)
    router.complete(MSGS)
    with pytest.raises(SpendCapReachedError) as raised:
        router.complete(MSGS)
    assert isinstance(raised.value, DailyCapReachedError) and raised.value.cap == 1


def test_a_request_that_falls_back_to_a_second_route_counts_twice() -> None:
    down = Port("luna-m", raises=LLMTimeoutError("slow"))
    up = Port("sol-m")
    router = _router([_cloud(down), _cloud(up, "sol", RouteTier.STEP_UP)], cap=2)

    router.complete(MSGS)  # luna timed out, sol answered: two requests left the machine

    assert (down.sent, up.sent) == (1, 1)
    with pytest.raises(DailyCapReachedError):
        router.complete(MSGS)
    assert (down.sent, up.sent) == (1, 1)


def test_a_local_route_is_never_counted() -> None:
    local = Port("home-box")
    router = _router([ModelRoute("home-box", RouteTier.LOCAL, "home-box", local)], cap=1)

    for _ in range(5):
        router.complete(MSGS)

    assert local.sent == 5


def test_a_local_route_still_answers_once_the_daily_cap_is_reached() -> None:
    cloud, local = Port("luna-m"), Port("home-box")
    router = _router(
        [_cloud(cloud), ModelRoute("home-box", RouteTier.LOCAL, "home-box", local)], cap=1
    )
    assert router.complete(MSGS).route == "luna"

    answer = router.complete(MSGS)

    assert answer.route == "home-box" and cloud.sent == 1


def test_the_count_starts_again_at_midnight_ist() -> None:
    clock = Clock(datetime(2026, 12, 15, 18, 29, tzinfo=timezone.utc))  # 23:59 IST
    port = Port()
    router = _router([_cloud(port)], cap=1, clock=clock)
    router.complete(MSGS)
    with pytest.raises(DailyCapReachedError):
        router.complete(MSGS)

    clock.at = datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc)  # 00:00 IST, next day
    router.complete(MSGS)

    assert port.sent == 2


def test_the_ist_day_window_is_midnight_to_midnight_in_naive_utc() -> None:
    start, end = ist_day_window_utc(NOON_IST)
    assert start == datetime(2026, 12, 14, 18, 30)
    assert end == start + timedelta(days=1)
    assert ist_day_window_utc(datetime(2026, 12, 15, 18, 30, tzinfo=timezone.utc))[0] == end


def test_a_clock_with_no_time_zone_is_refused_rather_than_guessed() -> None:
    with pytest.raises(ValueError):
        ist_day_window_utc(datetime(2026, 12, 15, 6, 30))


def test_each_cap_hit_is_reported_once_as_a_name_and_nothing_else() -> None:
    seen: list[str] = []
    router = _router([_cloud(Port())], cap=1, on_cap_hit=seen.append)
    router.complete(MSGS)
    assert seen == []

    for _ in range(2):
        with pytest.raises(DailyCapReachedError):
            router.complete(MSGS)

    assert seen == ["daily_call_cap", "daily_call_cap"]


def test_a_metrics_fault_never_changes_the_refusal() -> None:
    def broken(name: str) -> None:
        raise RuntimeError("Anil Kumar 550000")

    router = _router([_cloud(Port())], cap=1, on_cap_hit=broken)
    router.complete(MSGS)
    with pytest.raises(DailyCapReachedError):
        router.complete(MSGS)


def test_a_cap_below_one_cannot_be_configured() -> None:
    with pytest.raises(LLMConfigError):
        _router([_cloud(Port())], cap=0)
    with pytest.raises(ValueError):
        RouterSettings(daily_call_cap=0)


# -- the settings --------------------------------------------------------------------


def _settings_file(tmp_path, llm: dict[str, Any]):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"llm": llm}))
    return path


def test_the_daily_cap_defaults_to_fifty_in_the_settings(tmp_path) -> None:
    assert RouterSettings().daily_call_cap == 50
    assert load_router_settings(_settings_file(tmp_path, {})).daily_call_cap == 50


def test_the_daily_cap_is_read_from_llm_daily_call_cap(tmp_path) -> None:
    assert load_router_settings(_settings_file(tmp_path, {"daily_call_cap": 7})).daily_call_cap == 7


def test_the_shipped_settings_file_names_the_cap_of_fifty() -> None:
    shipped = Path(__file__).resolve().parents[4] / "data" / "settings.json"  # not the tests' copy

    assert json.loads(shipped.read_text())["llm"]["daily_call_cap"] == 50


# -- the turn ----------------------------------------------------------------------------


def test_a_turn_that_reaches_the_cap_ends_with_its_own_outcome_and_sends_nothing_more() -> None:
    luna = fake("luna", [_ctx_call(1), _rec("Done.")])
    sol = fake("sol", [_rec("Done.")])
    rig = make_rig(llm=router_of(luna, sol, daily_call_cap=1))

    result = rig.ask("What is the date today?")

    assert result.outcome is TurnOutcome.DAILY_CAP_REACHED
    assert rig.recorder.records[0].outcome is TurnOutcome.DAILY_CAP_REACHED
    assert (len(luna.requests), len(sol.requests)) == (1, 0)  # the second call went nowhere
    assert result.daily_call_cap == 1
    assert "midnight IST" in result.text


def test_a_turn_under_the_cap_is_unaffected_and_carries_no_cap_figure() -> None:
    rig = make_rig(llm=router_of(fake("luna", [_rec("Done.")]), fake("sol", []), daily_call_cap=5))

    result = rig.ask("What is the date today?")

    assert result.outcome is TurnOutcome.ANSWERED and result.daily_call_cap is None


def test_the_factory_passes_the_cap_and_the_metric_hook_to_the_router() -> None:
    from loan_manager.infrastructure.llm.router_factory import build_router
    from loan_manager.infrastructure.llm.settings import LLMSettings, default_routes

    base = LLMSettings(
        base_url="https://openrouter.ai/api/v1", model="m", api_key_env="K",
        max_steps=6, timeout_s=60,
    )
    hits: list[str] = []
    router = build_router(
        RouterSettings(daily_call_cap=2, routes=default_routes()),
        base,
        NoSpendMeter(),
        client_factory=lambda settings, api_key=None: Port(settings.model),
        on_cap_hit=hits.append,
    )
    assert router.daily_call_cap == 2
    for _ in range(2):
        router.complete(MSGS)
    with pytest.raises(DailyCapReachedError):
        router.complete(MSGS)
    assert hits == ["daily_call_cap"]


# -- review S1: a cap that refuses the last route is why nothing answered ---------------------


def test_a_fallback_that_meets_the_daily_cap_raises_the_cap_not_the_first_routes_failure() -> None:
    luna = Port("luna-m", raises=LLMTimeoutError("slow"))  # call 1 of 1, and it times out
    sol = Port("sol-m")
    router = _router([_cloud(luna), _cloud(sol, "sol", RouteTier.STEP_UP)], cap=1)

    with pytest.raises(DailyCapReachedError):
        router.complete(MSGS)

    assert (luna.sent, sol.sent) == (1, 0)  # Sol was refused and sent nothing


def test_a_fallback_that_meets_the_monthly_cap_raises_the_cap_not_the_failure() -> None:
    class OneCallLedger:
        """Grants the first reservation, then refuses on the month."""

        def __init__(self) -> None:
            self.granted = 0

        def month_to_date_usd(self) -> Decimal:
            return Decimal(0)

        recorded_usd = month_to_date_usd

        def reserve(self, turn_id, estimate, cap, daily_cap=None) -> str:
            if self.granted:
                raise SpendCapReachedError("the monthly cloud spending cap would be passed")
            self.granted += 1
            return "r1"

        def settle(self, reservation_id, actual) -> None:
            return None

        def end_turn(self, turn_id) -> None:
            return None

    luna = Port("luna-m", raises=LLMTimeoutError("slow"))
    sol = Port("sol-m")
    router = RoutingLLM(
        [_cloud(luna), _cloud(sol, "sol", RouteTier.STEP_UP)],
        cost_estimator=FlatRateEstimator(),
        meter=OneCallLedger(),
        now=Clock(NOON_IST),
    )

    with pytest.raises(SpendCapReachedError) as raised:
        router.complete(MSGS)

    assert not isinstance(raised.value, DailyCapReachedError)
    assert (luna.sent, sol.sent) == (1, 0)


def test_a_turn_whose_fallback_meets_the_daily_cap_ends_as_daily_cap_reached() -> None:
    luna = Port("luna-m", raises=LLMTimeoutError("slow"))
    sol = Port("sol-m")
    llm = _router([_cloud(luna), _cloud(sol, "sol", RouteTier.STEP_UP)], cap=1)
    rig = make_rig(llm=llm)

    result = rig.ask("What is the date today?")

    assert result.outcome is TurnOutcome.DAILY_CAP_REACHED  # not the generic model error
    assert (luna.sent, sol.sent) == (1, 0)
    assert "midnight IST" in result.text
