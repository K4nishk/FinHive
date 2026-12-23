"""#74 LLMRouter: route order, fallback rules, step-up, the masking gate in front
of every route, the allow_cloud switch and the monthly spending cap.

Recorded fakes only: a `Port` here is a stand-in `LLMPort`; nothing opens a socket.
OWASP rows: LLM02 (gate), LLM06 (cap), ASI08 (provider down), ASI10 (switch).
"""
from __future__ import annotations

import contextlib
from decimal import Decimal
from typing import Any

import pytest
from loan_manager.application.agent.llm_port import (
    Completion,
    LLMConfigError,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
    Usage,
)
from loan_manager.application.agent.llm_router import (
    ESTIMATED_PRICE_VERSION,
    RESERVE_COMPLETION_TOKENS,
    STEP_UP_AFTER_STEPS,
    CloudDisabledError,
    MaskingViolation,
    ModelRoute,
    NoSpendMeter,
    RawMoneyGate,
    RouteTier,
    RoutingLLM,
    SpendCapReachedError,
    TokenMapGate,
    UnpricedModelError,
)
from loan_manager.application.agent.tokeniser import TokenMap

from .conftest import demo_securities, uow_factory_for


class TableEstimator:
    """The configured price per token, as a dict: USD per million tokens."""

    def __init__(self, table: dict[str, tuple[str, str]]) -> None:
        self.table = {m: (Decimal(p), Decimal(c)) for m, (p, c) in table.items()}

    def estimate(self, model: str, prompt_tokens: int, completion_tokens: int):
        if model not in self.table:
            return None
        prompt, completion = self.table[model]
        return (prompt_tokens * prompt + completion_tokens * completion) / Decimal(1_000_000)


# The two GPT routes are priced as in prices.json; the home box is free and needs none.
ESTIMATOR = TableEstimator(
    {"openai/gpt-6-luna": ("0.10", "0.50"), "openai/gpt-6.1-sol": ("2.00", "10.00")}
)


def _router(routes, **kw) -> RoutingLLM:
    # an explicit "no recording meter", for the tests that do not care
    kw.setdefault("meter", NoSpendMeter())
    return RoutingLLM(routes, cost_estimator=ESTIMATOR, **kw)


SECRET = "Anil Kumar owes 5,50,000"  # noqa: S105 - an exception text that must never be copied


class Port:
    def __init__(self, model: str, *, cost: str | None = None, raises: Exception | None = None):
        self.model = model
        self.cost = Decimal(cost) if cost is not None else None
        self.raises = raises
        self.calls: list[Any] = []

    def complete(self, messages, tools=None) -> Completion:
        self.calls.append(list(messages))
        if self.raises is not None:
            raise self.raises
        return Completion(
            content="ok", tool_calls=(), finish_reason="stop", model=self.model,
            usage=Usage(10, 2, 1.0, self.cost, None),
        )


class Meter:
    def __init__(self, spent: str) -> None:
        self.spent = Decimal(spent)

    def month_to_date_usd(self) -> Decimal:
        return self.spent


class Gate:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.checks = 0

    def check(self, messages) -> None:
        self.checks += 1
        if self.fail:
            raise MaskingViolation("blocked")


MSGS = [{"role": "user", "content": "hello"}]


def _routes(local=None, luna=None, sol=None) -> tuple[list[ModelRoute], dict[str, Port]]:
    ports = {
        "local": local or Port("local-model"),
        "luna": luna or Port("openai/gpt-6-luna"),
        "sol": sol or Port("openai/gpt-6.1-sol"),
    }
    routes = [
        ModelRoute("home-box", RouteTier.LOCAL, "local-model", ports["local"]),
        ModelRoute("openrouter-luna", RouteTier.PRIMARY, "openai/gpt-6-luna", ports["luna"]),
        ModelRoute("openrouter-sol", RouteTier.STEP_UP, "openai/gpt-6.1-sol", ports["sol"]),
    ]
    return routes, ports


def _cloud_only(ports) -> list[ModelRoute]:
    return [
        ModelRoute("openrouter-luna", RouteTier.PRIMARY, "openai/gpt-6-luna", ports["luna"]),
        ModelRoute("openrouter-sol", RouteTier.STEP_UP, "openai/gpt-6.1-sol", ports["sol"]),
    ]


# ── routing ────────────────────────────────────────────────────────────────


def test_primary_route_answers_first_and_is_labelled_cloud() -> None:
    routes, ports = _routes()
    router = _router(_cloud_only(ports))

    routed = router.complete(MSGS)

    assert routed.route == "openrouter-luna"
    assert routed.completion.model == "openai/gpt-6-luna"
    assert routed.tier is RouteTier.PRIMARY and routed.from_cloud is True
    assert routed.fell_back is False and routed.fallback_reason is None
    assert ports["sol"].calls == []


def test_a_serving_home_box_answers_first_and_is_not_labelled_cloud() -> None:
    routes, ports = _routes()

    routed = _router(routes).complete(MSGS)

    assert routed.route == "home-box"
    assert routed.from_cloud is False
    assert ports["luna"].calls == []


def test_step_up_starts_at_the_step_up_route() -> None:
    routes, ports = _routes()

    routed = _router(_cloud_only(ports)).complete(MSGS, step_up=True)

    assert routed.route == "openrouter-sol"
    assert routed.tier is RouteTier.STEP_UP
    assert ports["luna"].calls == []


@pytest.mark.parametrize("exc", [LLMTimeoutError, LLMUnavailableError, LLMResponseError])
def test_fallback_on_timeout_unavailable_or_bad_response_names_the_type_only(exc) -> None:
    routes, ports = _routes(luna=Port("luna", raises=exc(SECRET)))

    routed = _router(_cloud_only(ports)).complete(MSGS)

    assert routed.route == "openrouter-sol"
    assert routed.fell_back is True
    assert routed.fallback_reason == exc.__name__
    assert SECRET not in repr(routed)


def test_any_other_error_does_not_fall_back() -> None:
    routes, ports = _routes(luna=Port("luna", raises=LLMConfigError("no key")))

    with pytest.raises(LLMConfigError):
        _router(_cloud_only(ports)).complete(MSGS)

    assert ports["sol"].calls == []


def test_provider_down_tries_each_route_once_then_raises() -> None:
    """ASI08: bounded fallback. Every route down ends the call; no retry storm."""
    routes, ports = _routes(
        luna=Port("luna", raises=LLMUnavailableError("down", status=503)),
        sol=Port("sol", raises=LLMTimeoutError("slow")),
    )

    with pytest.raises(LLMTimeoutError):
        _router(_cloud_only(ports)).complete(MSGS)

    assert len(ports["luna"].calls) == 1 and len(ports["sol"].calls) == 1


def test_step_up_after_steps_constant_is_four() -> None:
    assert STEP_UP_AFTER_STEPS == 4


# ── the masking gate ───────────────────────────────────────────────────────


def test_a_failed_gate_sends_nothing_and_never_falls_back() -> None:
    routes, ports = _routes()
    router = _router(routes, gate=Gate(fail=True))

    with pytest.raises(MaskingViolation):
        router.complete(MSGS)

    assert all(p.calls == [] for p in ports.values())


def test_the_gate_runs_before_every_route_the_local_one_included() -> None:
    routes, ports = _routes(
        local=Port("local", raises=LLMUnavailableError("down")),
        luna=Port("luna", raises=LLMTimeoutError("slow")),
    )
    gate = Gate()

    routed = _router(routes, gate=gate).complete(MSGS)

    assert routed.route == "openrouter-sol"
    assert gate.checks == 3  # home-box, luna, sol


def test_raw_money_gate_refuses_a_raw_amount_and_passes_tokens() -> None:
    RawMoneyGate().check([{"role": "user", "content": "total AMOUNT_1 for G001, due 2026-09-30"}])

    with pytest.raises(MaskingViolation) as info:
        RawMoneyGate().check([{"role": "tool", "content": "owes ₹5,50,000.00"}])

    assert "5,50,000" not in str(info.value)


def test_token_map_gate_refuses_a_protected_name_without_echoing_it() -> None:
    token_map = TokenMap(_resolver(), protected={"borrower_name": ["rohan kapadia"]})

    TokenMapGate(token_map).check([{"role": "user", "content": "how is B001?"}])
    with pytest.raises(MaskingViolation) as info:
        TokenMapGate(token_map).check([{"role": "user", "content": "how is Rohan Kapadia?"}])

    assert "rohan" not in str(info.value).lower()


def _resolver():
    from loan_manager.application.use_cases.securities.build_entity_resolver import (
        BuildEntityResolver,
    )
    from loan_manager.application.use_cases.securities.get_autocomplete import GetAutocompleteValues

    return BuildEntityResolver(
        GetAutocompleteValues(uow_factory_for(demo_securities(), []))
    ).execute()


# ── allow_cloud (ASI10) ────────────────────────────────────────────────────


def test_allow_cloud_off_makes_no_cloud_call() -> None:
    routes, ports = _routes(local=Port("local"))
    # a router with the cloud switched off and the home box disabled: no route
    cloud_only = _cloud_only(ports)

    with pytest.raises(CloudDisabledError):
        _router(cloud_only, allow_cloud=False).complete(MSGS)
    with pytest.raises(CloudDisabledError):
        _router(cloud_only, allow_cloud=False).complete(MSGS, step_up=True)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


def test_allow_cloud_off_still_uses_a_local_route() -> None:
    routes, ports = _routes()

    routed = _router(routes, allow_cloud=False).complete(MSGS)

    assert routed.route == "home-box"
    assert ports["luna"].calls == [] and ports["sol"].calls == []


def test_allow_cloud_off_never_falls_back_to_cloud_when_local_fails() -> None:
    routes, ports = _routes(local=Port("local", raises=LLMUnavailableError("down")))

    with pytest.raises(LLMUnavailableError):
        _router(routes, allow_cloud=False).complete(MSGS)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


# ── the monthly spending cap (LLM06) ───────────────────────────────────────


def test_at_the_cap_no_cloud_call_is_made() -> None:
    routes, ports = _routes()

    with pytest.raises(SpendCapReachedError):
        _router(_cloud_only(ports), meter=Meter("5.00"), cap_usd=Decimal("5")).complete(MSGS)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


def test_just_under_the_cap_still_answers_and_warns_from_80_percent() -> None:
    routes, ports = _routes()
    router = _router(_cloud_only(ports), meter=Meter("4.00"), cap_usd=Decimal("5"))

    assert router.spend_status().warn is True
    assert router.spend_status().reached is False
    assert router.complete(MSGS).route == "openrouter-luna"


def test_below_80_percent_does_not_warn() -> None:
    routes, ports = _routes()

    router = _router(_cloud_only(ports), meter=Meter("3.99"), cap_usd=Decimal("5"))
    status = router.spend_status()

    assert status.warn is False and status.reached is False


def test_this_turns_own_spend_counts_toward_the_cap() -> None:
    routes, ports = _routes(luna=Port("luna", cost="0.03"))
    router = _router(_cloud_only(ports), meter=Meter("4.98"), cap_usd=Decimal("5"))

    router.complete(MSGS)  # 4.98 < 5.00: allowed; costs 0.03
    with pytest.raises(SpendCapReachedError):
        router.complete(MSGS)

    assert len(ports["luna"].calls) == 1


def test_ending_a_turn_hands_its_spend_to_the_recording_meter() -> None:
    """The in-process ledger holds a turn's spend only until the turn is recorded."""
    routes, ports = _routes(luna=Port("luna", cost="0.03"))
    router = _router(_cloud_only(ports), meter=Meter("4.98"), cap_usd=Decimal("5"))
    view = router.with_gate(Gate())
    view.complete(MSGS)

    assert view.spend_status().spent_usd == Decimal("5.01")  # the turn counts while it runs
    view.end_turn()

    assert router.with_gate(Gate()).spend_status().spent_usd == Decimal("4.98")


def test_a_local_route_still_answers_at_the_cap() -> None:
    routes, ports = _routes()

    routed = _router(routes, meter=Meter("9"), cap_usd=Decimal("5")).complete(MSGS)

    assert routed.route == "home-box"


def test_a_zero_cap_is_always_reached() -> None:
    routes, ports = _routes()

    with pytest.raises(SpendCapReachedError):
        _router(_cloud_only(ports), meter=Meter("0"), cap_usd=Decimal("0")).complete(MSGS)


def test_single_wraps_a_bare_port_as_one_route() -> None:
    port = Port("bare")

    routed = RoutingLLM.single(port).complete(MSGS)

    assert routed.completion.model == "bare" and len(port.calls) == 1


# ── #85: no free unknowns, and the cap is reserved before the call ──────────


def test_a_router_cannot_be_built_without_a_cost_estimator() -> None:
    """LLM06 finding 1: `unknown_cost=None` used to be the default."""
    routes, ports = _routes()

    with pytest.raises(TypeError):
        RoutingLLM(_cloud_only(ports), meter=Meter("0"))  # type: ignore[call-arg]


def test_a_cloud_model_with_no_configured_price_cannot_be_built_into_a_router() -> None:
    port = Port("mystery")
    route = ModelRoute("mystery", RouteTier.PRIMARY, "vendor/mystery", port)

    with pytest.raises(UnpricedModelError) as info:
        _router([route])

    assert "vendor/mystery" in str(info.value) and port.calls == []


def test_a_model_whose_price_is_withdrawn_cannot_be_routed_to() -> None:
    routes, ports = _routes()
    estimator = TableEstimator({"openai/gpt-6-luna": ("0.10", "0.50")})
    router = RoutingLLM(
        _cloud_only(ports)[:1], cost_estimator=estimator, meter=NoSpendMeter()
    )
    estimator.table.clear()  # the price table lost the model after the router was built

    with pytest.raises(UnpricedModelError):
        router.complete(MSGS)

    assert ports["luna"].calls == []


def test_a_local_route_needs_no_price() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(
        routes[:1], cost_estimator=TableEstimator({}), meter=NoSpendMeter()
    ).complete(MSGS)

    assert routed.route == "home-box" and routed.completion.usage.cost_usd == Decimal(0)


def test_an_unreported_cost_is_charged_at_the_models_configured_price_per_token() -> None:
    """LLM06 finding 1: an unreported cost used to be counted as free. Luna:
    10 prompt tokens at 0.10 and 2 completion tokens at 0.50 per Mtok."""
    routes, ports = _routes()

    routed = _router(_cloud_only(ports)).complete(MSGS)

    usage = routed.completion.usage
    assert usage.cost_usd == Decimal("0.000002")  # (10 * 0.10 + 2 * 0.50) / 1e6
    assert usage.price_version == ESTIMATED_PRICE_VERSION


def test_the_charge_follows_the_model_that_answered_not_the_dearest() -> None:
    routes, ports = _routes()

    routed = _router(_cloud_only(ports)).complete(MSGS, step_up=True)

    assert routed.route == "openrouter-sol"
    assert routed.completion.usage.cost_usd == Decimal("0.000040")  # (10 * 2 + 2 * 10) / 1e6


def test_a_response_with_no_token_counts_is_charged_the_reservation() -> None:
    class NoUsage(Port):
        def complete(self, messages, tools=None) -> Completion:
            self.calls.append(list(messages))
            return Completion("ok", (), "stop", self.model, Usage(None, None, 1.0, None, None))

    routes, ports = _routes(luna=NoUsage("luna"))

    routed = _router(_cloud_only(ports)).complete(MSGS)

    # prompt size is the estimate of the outbound body; reply size is the reserved one
    charged = routed.completion.usage.cost_usd
    assert charged is not None
    assert charged >= Decimal(RESERVE_COMPLETION_TOKENS) * Decimal("0.5") / Decimal(1_000_000)
    assert routed.completion.usage.price_version == ESTIMATED_PRICE_VERSION


def test_a_reported_cost_is_never_replaced_by_the_estimate() -> None:
    routes, ports = _routes(luna=Port("luna", cost="0.01"))

    routed = _router(_cloud_only(ports)).complete(MSGS)

    assert routed.completion.usage.cost_usd == Decimal("0.01")
    assert routed.completion.usage.price_version is None


def test_a_local_call_costs_zero_not_unknown() -> None:
    routes, ports = _routes()

    routed = _router(routes).complete(MSGS)

    assert routed.route == "home-box"
    assert routed.completion.usage.cost_usd == Decimal(0)


def test_unpriced_calls_cannot_walk_a_turn_past_the_cap() -> None:
    """The #74 probe: 200 unpriced calls at $4.99 of $5 all went out."""

    class Counted(Port):
        def complete(self, messages, tools=None) -> Completion:
            self.calls.append(list(messages))
            return Completion("ok", (), "stop", self.model, Usage(20, 1000, 1.0, None, None))

    routes, ports = _routes(luna=Counted("luna"))
    router = _router(_cloud_only(ports), meter=Meter("4.998"), cap_usd=Decimal("5"))

    sent = 0
    for _ in range(200):
        try:
            router.complete(MSGS)
        except SpendCapReachedError:
            break
        sent += 1

    assert 0 < sent <= 4  # 0.002 of headroom at 0.0005 a call
    assert router.spend_status().spent_usd <= Decimal("5.00")


class SpyLedger:
    """A ledger that records the order of events and holds the cap."""

    def __init__(self, spent: str = "0") -> None:
        self.spent = Decimal(spent)
        self.events: list[tuple[str, Any]] = []

    def month_to_date_usd(self) -> Decimal:
        return self.spent

    recorded_usd = month_to_date_usd

    def reserve(self, turn_id: str, estimate: Decimal, cap: Decimal, daily_cap=None) -> str:
        self.events.append(("reserve", estimate))
        if self.spent + estimate > cap:
            raise SpendCapReachedError("full")
        self.spent += estimate
        return f"r{len(self.events)}"

    def settle(self, reservation_id: str, actual: Decimal) -> None:
        self.events.append(("settle", actual))

    def end_turn(self, turn_id: str) -> None:
        self.events.append(("end", turn_id))


def test_the_estimate_is_reserved_before_the_call_is_sent_and_settled_after() -> None:
    """LLM06 finding 3."""
    ledger = SpyLedger()

    class Watching(Port):
        def complete(self, messages, tools=None) -> Completion:
            self.at_send = list(ledger.events)  # what the ledger held when the call went out
            return super().complete(messages, tools)

    routes, ports = _routes(luna=Watching("luna", cost="0.03"))

    _router(_cloud_only(ports), meter=ledger).complete(MSGS)

    assert [kind for kind, _ in ports["luna"].at_send] == ["reserve"]
    assert [kind for kind, _ in ledger.events] == ["reserve", "settle"]
    assert ledger.events[1][1] == Decimal("0.03")  # settled at the real cost


def test_the_reservation_covers_a_long_reply_not_just_the_prompt() -> None:
    ledger = SpyLedger()
    routes, ports = _routes()

    _router(_cloud_only(ports), meter=ledger).complete(MSGS)

    reserved = ledger.events[0][1]
    assert reserved >= Decimal(RESERVE_COMPLETION_TOKENS) * Decimal("0.5") / Decimal(1_000_000)


def test_a_call_that_does_not_fit_the_headroom_is_never_sent() -> None:
    ledger = SpyLedger("4.9999")
    routes, ports = _routes()

    with pytest.raises(SpendCapReachedError):
        _router(_cloud_only(ports), meter=ledger, cap_usd=Decimal("5")).complete(MSGS)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


@pytest.mark.parametrize(
    ("exc", "settled"),
    [
        pytest.param(LLMUnavailableError("x", status=503), Decimal(0), id="http-error-status"),
        pytest.param(LLMUnavailableError("x", status=429), Decimal(0), id="http-429"),
        pytest.param(LLMUnavailableError("x"), None, id="dropped-connection-no-status"),
        pytest.param(LLMTimeoutError("x"), None, id="timeout"),
        pytest.param(LLMResponseError("x"), None, id="unreadable-reply"),
    ],
)
def test_a_failed_attempt_is_released_unless_the_provider_may_have_billed_it(exc, settled) -> None:
    """Only a real HTTP error status is a refusal that cost nothing. A connection
    that dropped with no status may have dropped while the reply was read, after
    the provider did the work, so it keeps its estimate like a timeout does."""
    ledger = SpyLedger()
    routes, ports = _routes(luna=Port("luna", raises=exc))

    _router(_cloud_only(ports), meter=ledger).complete(MSGS)

    luna_events = ledger.events[:2]
    assert luna_events[0][0] == "reserve"
    if settled is None:
        assert luna_events[1][0] == "reserve"  # no settle: the reservation stands at the estimate
    else:
        assert luna_events[1] == ("settle", settled)


def test_two_concurrent_turns_cannot_both_spend_the_same_headroom() -> None:
    """LLM06 finding 3, the probe: 4.90 of 5.00 and two turns at once went to 5.90."""
    import threading

    arrived = threading.Barrier(2)

    class Slow(Port):
        def complete(self, messages, tools=None) -> Completion:
            with contextlib.suppress(threading.BrokenBarrierError):
                arrived.wait(timeout=0.5)  # both calls in flight together, if both were sent
            return super().complete(messages, tools)

    routes, ports = _routes(luna=Slow("luna", cost="0.06"))
    dear = TableEstimator({"openai/gpt-6-luna": ("0", "30")})  # a 2000-token reply reserves 0.06
    router = RoutingLLM(
        _cloud_only(ports)[:1], cost_estimator=dear, meter=Meter("4.94"), cap_usd=Decimal("5")
    )
    outcomes: list[str] = []

    def turn() -> None:
        view = router.with_gate(Gate())
        try:
            view.complete(MSGS)
            outcomes.append("sent")
        except SpendCapReachedError:
            outcomes.append("refused")

    threads = [threading.Thread(target=turn) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["refused", "sent"]
    assert len(ports["luna"].calls) == 1
    assert router.spend_status().spent_usd == Decimal("5.00")


def test_recorded_status_reads_the_meter_alone() -> None:
    routes, ports = _routes(luna=Port("luna", cost="1.00"))
    router = _router(_cloud_only(ports), meter=Meter("1.00"), cap_usd=Decimal("5"))
    router.complete(MSGS)

    assert router.spend_status().spent_usd == Decimal("2.00")  # to decide the next call
    assert router.recorded_spend_status().spent_usd == Decimal("1.00")  # to show the person


# ── #85 review fix S2: no router without a spend meter ─────────────────────


def test_a_router_cannot_be_built_without_a_spend_meter() -> None:
    routes, ports = _routes()

    with pytest.raises(TypeError):
        RoutingLLM(_cloud_only(ports), cost_estimator=ESTIMATOR)  # type: ignore[call-arg]


def test_a_router_with_no_recording_meter_still_holds_the_cap_across_turns() -> None:
    """The review's probe: 30 turns at $0.50 went out against a $5 cap, because each
    turn's spend was dropped when the turn ended and no meter ever took it over."""
    routes, ports = _routes(luna=Port("luna", cost="0.50"))
    router = _router(_cloud_only(ports), meter=NoSpendMeter(), cap_usd=Decimal("5"))

    sent = 0
    for _ in range(30):
        view = router.with_gate(Gate())
        try:
            view.complete(MSGS)
            sent += 1
        except SpendCapReachedError:
            break
        finally:
            view.end_turn()

    assert sent <= 10
