"""#74 LLMRouter: route order, fallback rules, step-up, the masking gate in front
of every route, the allow_cloud switch and the monthly spending cap.

Recorded fakes only: a `Port` here is a stand-in `LLMPort`; nothing opens a socket.
OWASP rows: LLM02 (gate), LLM06 (cap), ASI08 (provider down), ASI10 (switch).
"""
from __future__ import annotations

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
    STEP_UP_AFTER_STEPS,
    CloudDisabledError,
    MaskingViolation,
    ModelRoute,
    RawMoneyGate,
    RouteTier,
    RoutingLLM,
    SpendCapReachedError,
    TokenMapGate,
)
from loan_manager.application.agent.tokeniser import TokenMap

from .conftest import demo_loans, uow_factory_for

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
    router = RoutingLLM(_cloud_only(ports))

    routed = router.complete(MSGS)

    assert routed.route == "openrouter-luna"
    assert routed.completion.model == "openai/gpt-6-luna"
    assert routed.tier is RouteTier.PRIMARY and routed.from_cloud is True
    assert routed.fell_back is False and routed.fallback_reason is None
    assert ports["sol"].calls == []


def test_a_serving_home_box_answers_first_and_is_not_labelled_cloud() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(routes).complete(MSGS)

    assert routed.route == "home-box"
    assert routed.from_cloud is False
    assert ports["luna"].calls == []


def test_step_up_starts_at_the_step_up_route() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(_cloud_only(ports)).complete(MSGS, step_up=True)

    assert routed.route == "openrouter-sol"
    assert routed.tier is RouteTier.STEP_UP
    assert ports["luna"].calls == []


@pytest.mark.parametrize("exc", [LLMTimeoutError, LLMUnavailableError, LLMResponseError])
def test_fallback_on_timeout_unavailable_or_bad_response_names_the_type_only(exc) -> None:
    routes, ports = _routes(luna=Port("luna", raises=exc(SECRET)))

    routed = RoutingLLM(_cloud_only(ports)).complete(MSGS)

    assert routed.route == "openrouter-sol"
    assert routed.fell_back is True
    assert routed.fallback_reason == exc.__name__
    assert SECRET not in repr(routed)


def test_any_other_error_does_not_fall_back() -> None:
    routes, ports = _routes(luna=Port("luna", raises=LLMConfigError("no key")))

    with pytest.raises(LLMConfigError):
        RoutingLLM(_cloud_only(ports)).complete(MSGS)

    assert ports["sol"].calls == []


def test_provider_down_tries_each_route_once_then_raises() -> None:
    """ASI08: bounded fallback. Every route down ends the call; no retry storm."""
    routes, ports = _routes(
        luna=Port("luna", raises=LLMUnavailableError("down", status=503)),
        sol=Port("sol", raises=LLMTimeoutError("slow")),
    )

    with pytest.raises(LLMTimeoutError):
        RoutingLLM(_cloud_only(ports)).complete(MSGS)

    assert len(ports["luna"].calls) == 1 and len(ports["sol"].calls) == 1


def test_step_up_after_steps_constant_is_four() -> None:
    assert STEP_UP_AFTER_STEPS == 4


# ── the masking gate ───────────────────────────────────────────────────────


def test_a_failed_gate_sends_nothing_and_never_falls_back() -> None:
    routes, ports = _routes()
    router = RoutingLLM(routes, gate=Gate(fail=True))

    with pytest.raises(MaskingViolation):
        router.complete(MSGS)

    assert all(p.calls == [] for p in ports.values())


def test_the_gate_runs_before_every_route_the_local_one_included() -> None:
    routes, ports = _routes(
        local=Port("local", raises=LLMUnavailableError("down")),
        luna=Port("luna", raises=LLMTimeoutError("slow")),
    )
    gate = Gate()

    routed = RoutingLLM(routes, gate=gate).complete(MSGS)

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
    from loan_manager.application.use_cases.loans.build_entity_resolver import BuildEntityResolver
    from loan_manager.application.use_cases.loans.get_autocomplete import GetAutocompleteValues

    return BuildEntityResolver(
        GetAutocompleteValues(uow_factory_for(demo_loans(), []))
    ).execute()


# ── allow_cloud (ASI10) ────────────────────────────────────────────────────


def test_allow_cloud_off_makes_no_cloud_call() -> None:
    routes, ports = _routes(local=Port("local"))
    # a router with the cloud switched off and the home box disabled: no route
    cloud_only = _cloud_only(ports)

    with pytest.raises(CloudDisabledError):
        RoutingLLM(cloud_only, allow_cloud=False).complete(MSGS)
    with pytest.raises(CloudDisabledError):
        RoutingLLM(cloud_only, allow_cloud=False).complete(MSGS, step_up=True)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


def test_allow_cloud_off_still_uses_a_local_route() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(routes, allow_cloud=False).complete(MSGS)

    assert routed.route == "home-box"
    assert ports["luna"].calls == [] and ports["sol"].calls == []


def test_allow_cloud_off_never_falls_back_to_cloud_when_local_fails() -> None:
    routes, ports = _routes(local=Port("local", raises=LLMUnavailableError("down")))

    with pytest.raises(LLMUnavailableError):
        RoutingLLM(routes, allow_cloud=False).complete(MSGS)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


# ── the monthly spending cap (LLM06) ───────────────────────────────────────


def test_at_the_cap_no_cloud_call_is_made() -> None:
    routes, ports = _routes()

    with pytest.raises(SpendCapReachedError):
        RoutingLLM(_cloud_only(ports), meter=Meter("5.00"), cap_usd=Decimal("5")).complete(MSGS)

    assert ports["luna"].calls == [] and ports["sol"].calls == []


def test_just_under_the_cap_still_answers_and_warns_from_80_percent() -> None:
    routes, ports = _routes()
    router = RoutingLLM(_cloud_only(ports), meter=Meter("4.00"), cap_usd=Decimal("5"))

    assert router.spend_status().warn is True
    assert router.spend_status().reached is False
    assert router.complete(MSGS).route == "openrouter-luna"


def test_below_80_percent_does_not_warn() -> None:
    routes, ports = _routes()

    router = RoutingLLM(_cloud_only(ports), meter=Meter("3.99"), cap_usd=Decimal("5"))
    status = router.spend_status()

    assert status.warn is False and status.reached is False


def test_this_turns_own_spend_counts_toward_the_cap() -> None:
    routes, ports = _routes(luna=Port("luna", cost="0.03"))
    router = RoutingLLM(_cloud_only(ports), meter=Meter("4.98"), cap_usd=Decimal("5"))

    router.complete(MSGS)  # 4.98 < 5.00: allowed; costs 0.03
    with pytest.raises(SpendCapReachedError):
        router.complete(MSGS)

    assert len(ports["luna"].calls) == 1


def test_a_view_for_the_next_turn_starts_with_no_in_turn_spend() -> None:
    routes, ports = _routes(luna=Port("luna", cost="0.03"))
    router = RoutingLLM(_cloud_only(ports), meter=Meter("4.98"), cap_usd=Decimal("5"))
    router.complete(MSGS)

    assert router.with_gate(Gate()).spend_status().spent_usd == Decimal("4.98")


def test_a_local_route_still_answers_at_the_cap() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(routes, meter=Meter("9"), cap_usd=Decimal("5")).complete(MSGS)

    assert routed.route == "home-box"


def test_a_zero_cap_is_always_reached() -> None:
    routes, ports = _routes()

    with pytest.raises(SpendCapReachedError):
        RoutingLLM(_cloud_only(ports), meter=Meter("0"), cap_usd=Decimal("0")).complete(MSGS)


def test_single_wraps_a_bare_port_as_one_route() -> None:
    port = Port("bare")

    routed = RoutingLLM.single(port).complete(MSGS)

    assert routed.completion.model == "bare" and len(port.calls) == 1


# ── fix cycle: an unknown cost is not free ─────────────────────────────────


def _estimate(completion) -> Decimal:
    return Decimal("0.03")


def test_an_unpriced_cloud_call_is_counted_at_the_dearest_route() -> None:
    """LLM06: two calls at 4.98 of 5.00 used to both go out, whatever the count."""
    routes, ports = _routes()
    router = RoutingLLM(
        _cloud_only(ports), meter=Meter("4.98"), cap_usd=Decimal("5"), unknown_cost=_estimate
    )

    first = router.complete(MSGS)
    with pytest.raises(SpendCapReachedError):
        router.complete(MSGS)

    assert first.completion.usage.cost_usd == Decimal("0.03")
    assert first.completion.usage.price_version == "assumed-dearest-route"
    assert len(ports["luna"].calls) == 1


def test_an_unpriced_call_without_an_estimator_stays_unknown() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(_cloud_only(ports)).complete(MSGS)

    assert routed.completion.usage.cost_usd is None


def test_a_reported_cost_is_never_replaced_by_the_estimate() -> None:
    routes, ports = _routes(luna=Port("luna", cost="0.01"))

    routed = RoutingLLM(_cloud_only(ports), unknown_cost=_estimate).complete(MSGS)

    assert routed.completion.usage.cost_usd == Decimal("0.01")
    assert routed.completion.usage.price_version is None


def test_a_local_call_costs_zero_not_unknown() -> None:
    routes, ports = _routes()

    routed = RoutingLLM(routes, unknown_cost=_estimate).complete(MSGS)

    assert routed.route == "home-box"
    assert routed.completion.usage.cost_usd == Decimal(0)


def test_recorded_status_reads_the_meter_alone() -> None:
    routes, ports = _routes(luna=Port("luna", cost="1.00"))
    router = RoutingLLM(_cloud_only(ports), meter=Meter("1.00"), cap_usd=Decimal("5"))
    router.complete(MSGS)

    assert router.spend_status().spent_usd == Decimal("2.00")  # to decide the next call
    assert router.recorded_spend_status().spent_usd == Decimal("1.00")  # to show the person
