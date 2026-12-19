"""C3 S2 and N1: a turn that hits a limit or an outage after it drafted a change.

S2: in hosted mode a turn ends by its own deadline, router fallback included, before the request's
limit R (the answer is not a 504, and the slow second route is never called). N1: a draft made
before a daily cap, a monthly cap or an outage is SHOWN with the fixed sentence, never left
pending behind a bare 429 or 503. Real app, real turn graph; only the model ports are faked.
"""

# ruff: noqa: F811 - `stack` is a fixture imported from test_api_agent_ask, then used as a parameter
from __future__ import annotations

import time
from decimal import Decimal

from loan_manager import config
from loan_manager.application.agent.llm_port import LLMTimeoutError, LLMUnavailableError
from loan_manager.application.agent.llm_router import (
    FlatRateEstimator,
    ModelRoute,
    NoSpendMeter,
    RouteTier,
    RoutingLLM,
)
from loan_manager.application.interfaces.identity import Role

from .test_api_agent_ask import NAME, REF, URL, fake, rec, routed, stack  # noqa: F401
from .test_api_agent_confirm import decide

DRAFT = rec(calls=[("c1", "update_loan", {"ref_id": REF, "borrower_name": "N001"})])
QUESTION = f"Rename the borrower on loan {REF} to Rohan Kapadia"


def pending_reports(stack) -> list[str]:
    return [status for _, status in stack.reports() if status == "Pending"]


class Down:
    """A port that answers the first call from the script and then is down."""

    def __init__(self, first: dict) -> None:
        self.inner, self.calls = fake(first), 0

    def complete(self, messages, tools=None):
        self.calls += 1
        if self.calls == 1:
            return self.inner.complete(messages, tools)
        raise LLMUnavailableError(f"{NAME} is down", status=503)


# ---- N1: a draft is shown, whatever stopped the turn ------------------------------------------


def test_a_draft_made_before_an_outage_is_shown_not_hidden_behind_a_503(stack):
    stack.use(routed(Down(DRAFT)))

    got = stack.ask(QUESTION, Role.OWNER)

    assert got.status_code == 200
    body = got.json()
    assert body["outcome"] == "llm_error"
    assert body["proposal"] is not None and body["can_confirm"] is True
    assert NAME not in got.text
    assert pending_reports(stack) == ["Pending"]
    cancelled = decide(stack, "cancel", body["turn_id"], body["proposal"]["row_version"])
    assert cancelled.status_code == 200  # the person can see it and cancel it
    assert pending_reports(stack) == []


def test_a_draft_made_before_the_daily_cap_is_shown_not_hidden_behind_a_429(stack):
    stack.use(routed(fake(DRAFT, rec("Never sent.")), daily=1))

    got = stack.ask(QUESTION, Role.OWNER)

    assert got.status_code == 200
    body = got.json()
    assert body["outcome"] == "daily_cap_reached" and body["proposal"] is not None
    assert "daily limit" in body["answer"]
    assert pending_reports(stack) == ["Pending"]
    # the NEXT question meets the cap's own 429
    again = stack.ask("How many loans are there?", Role.OWNER)
    assert again.status_code == 429 and again.json()["code"] == "daily_limit_reached"


def test_a_draft_made_before_the_monthly_cap_is_shown_not_hidden_behind_a_429(stack):
    # the month's spend is over the cap once the first call has been made
    script = fake(DRAFT, rec("Never sent."))
    spent = {"over": False}

    class Port:
        def complete(self, messages, tools=None):
            spent["over"] = True
            return script.complete(messages, tools)

    class Meter:
        def month_to_date_usd(self):
            return Decimal(6 if spent["over"] else 0)

    stack.use(
        RoutingLLM(
            [ModelRoute("test", RouteTier.PRIMARY, "recorded/ask-web", Port())],
            cost_estimator=FlatRateEstimator(),
            meter=Meter(),
            cap_usd=Decimal(5),
        )
    )

    got = stack.ask(QUESTION, Role.OWNER)

    assert got.status_code == 200
    body = got.json()
    assert body["outcome"] == "spend_cap_reached" and body["proposal"] is not None
    assert pending_reports(stack) == ["Pending"]


# ---- S2: one deadline for the whole turn ---------------------------------------------------------


class SlowPort:
    """A cloud port that takes `seconds` (real time), then times out or answers."""

    def __init__(self, seconds: float, script=None, *, times_out: bool = False) -> None:
        self.seconds, self.script, self.times_out, self.calls = seconds, script, times_out, 0

    def complete(self, messages, tools=None):
        self.calls += 1
        time.sleep(self.seconds)
        if self.times_out:
            raise LLMTimeoutError("took too long")
        return self.script.complete(messages, tools)


def two_slow_routes(luna: SlowPort, sol: SlowPort) -> RoutingLLM:
    return RoutingLLM(
        [
            ModelRoute("openrouter-luna", RouteTier.PRIMARY, "recorded/ask-web", luna),
            ModelRoute("openrouter-sol", RouteTier.STEP_UP, "recorded/ask-web", sol),
        ],
        cost_estimator=FlatRateEstimator(),
        meter=NoSpendMeter(),
    )


def test_a_hosted_turn_with_a_stalling_first_route_ends_before_the_request_limit(
    stack, monkeypatch
):
    """R = 1.2 s (so a call is capped at 0.4 s and a step starts before 0.6 s). Step 1 drafts the
    change at 0.5 s; step 2's first route stalls 0.4 s and times out; the fallback route would
    take another 0.4 s and end the turn at about 1.3 s, past R. With one deadline for the turn it
    is never started: the answer comes in time, the slow route is not called and the draft is
    shown."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ASK_ENABLED_ENV, "1")
    monkeypatch.setenv(config.REQUEST_TIMEOUT_ENV, "1.2")
    script = fake(DRAFT, rec("Never reached."))

    class FirstThenStall(SlowPort):
        def complete(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                time.sleep(0.5)
                return script.complete(messages, tools)
            time.sleep(self.seconds)
            raise LLMTimeoutError("took too long")

    luna = FirstThenStall(0.4)
    sol = SlowPort(0.4, fake(rec("Too late.")))
    stack.use(two_slow_routes(luna, sol))
    started = time.monotonic()

    got = stack.ask(QUESTION, Role.OWNER)

    took = time.monotonic() - started
    assert got.status_code == 200, got.text  # not the middleware's 504
    assert took < 1.2
    assert sol.calls == 0  # no more model calls, so no more spend
    body = got.json()
    assert body["outcome"] == "llm_error" and body["proposal"] is not None
    assert pending_reports(stack) == ["Pending"]  # the draft is on the card, not hidden
    cancelled = decide(stack, "cancel", body["turn_id"], body["proposal"]["row_version"])
    assert cancelled.status_code == 200
