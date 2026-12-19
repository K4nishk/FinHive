"""C3 S2: a hosted turn has ONE deadline for starting model calls, and a router's fallback route
obeys it. REVFIX bounded a step (it starts only before R/2) and a call (R/3), assuming one call per
step; with a fallback route one step made two calls, so R/2 + R/3 + R/3 passed R. The view the turn
gets (`with_gate(..., start_calls_before=...)`) starts no call, fallback included, after that
moment. A fake clock: nothing sleeps.
"""

from __future__ import annotations

import pytest
from loan_manager.application.agent.llm_port import LLMTimeoutError
from loan_manager.application.agent.llm_router import (
    ModelRoute,
    NoSpendMeter,
    RouteTier,
    RoutingLLM,
)

from .test_llm_router import ESTIMATOR, MSGS, Gate, Port


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class StallingPort(Port):
    """A cloud port that takes `seconds` on the fake clock, then times out (or answers)."""

    def __init__(self, model: str, clock: Clock, seconds: float, *, answers: bool = False) -> None:
        super().__init__(model)
        self.clock, self.seconds, self.answers = clock, seconds, answers

    def complete(self, messages, tools=None):
        self.clock.now += self.seconds
        if not self.answers:
            self.calls.append(list(messages))
            raise LLMTimeoutError("took too long")
        return super().complete(messages, tools)


def two_routes(luna: Port, sol: Port) -> RoutingLLM:
    routes = [
        ModelRoute("openrouter-luna", RouteTier.PRIMARY, "openai/gpt-6-luna", luna),
        ModelRoute("openrouter-sol", RouteTier.STEP_UP, "openai/gpt-6.1-sol", sol),
    ]
    return RoutingLLM(routes, cost_estimator=ESTIMATOR, meter=NoSpendMeter())


def test_a_fallback_route_is_not_started_after_the_turns_deadline() -> None:
    clock = Clock()
    luna = StallingPort("openai/gpt-6-luna", clock, 40.0)  # R/3 of R = 120: a timeout
    sol = StallingPort("openai/gpt-6.1-sol", clock, 40.0, answers=True)
    clock.now = 59.0  # step 2 started just before R/2 = 60
    view = two_routes(luna, sol).with_gate(Gate(), start_calls_before=60.0, clock=clock)

    with pytest.raises(LLMTimeoutError):
        view.complete(MSGS)

    assert len(luna.calls) == 1
    assert sol.calls == []  # luna's timeout ended at 99 s: sol would have answered at 139 s > R
    assert clock.now == 99.0


def test_a_fallback_route_still_answers_inside_the_deadline() -> None:
    clock = Clock()
    luna = StallingPort("openai/gpt-6-luna", clock, 5.0)  # a quick failure
    sol = StallingPort("openai/gpt-6.1-sol", clock, 5.0, answers=True)
    view = two_routes(luna, sol).with_gate(Gate(), start_calls_before=60.0, clock=clock)

    routed = view.complete(MSGS)

    assert routed.route == "openrouter-sol" and routed.fell_back is True
    assert len(luna.calls) == 1 and len(sol.calls) == 1


def test_no_call_at_all_starts_once_the_deadline_has_passed() -> None:
    clock = Clock()
    luna = StallingPort("openai/gpt-6-luna", clock, 1.0, answers=True)
    sol = StallingPort("openai/gpt-6.1-sol", clock, 1.0, answers=True)
    clock.now = 60.0
    view = two_routes(luna, sol).with_gate(Gate(), start_calls_before=60.0, clock=clock)

    with pytest.raises(LLMTimeoutError):
        view.complete(MSGS)

    assert luna.calls == [] and sol.calls == []  # nothing reserved against the caps either


def test_a_view_with_no_deadline_falls_back_as_before() -> None:
    clock = Clock()
    luna = StallingPort("openai/gpt-6-luna", clock, 40.0)
    sol = StallingPort("openai/gpt-6.1-sol", clock, 40.0, answers=True)
    clock.now = 59.0
    view = two_routes(luna, sol).with_gate(Gate())  # the desktop: no deadline

    assert view.complete(MSGS).route == "openrouter-sol"
