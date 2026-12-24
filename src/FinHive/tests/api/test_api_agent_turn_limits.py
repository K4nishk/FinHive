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

from finhive_app import config
from finhive_app.api.ask_throttle import AskThrottle
from finhive_app.application.agent.llm_port import LLMTimeoutError, LLMUnavailableError
from finhive_app.application.agent.llm_router import (
    FlatRateEstimator,
    ModelRoute,
    NoSpendMeter,
    RouteTier,
    RoutingLLM,
)
from finhive_app.application.interfaces.identity import Role
from finhive_app.application.use_cases.agent.run_agent_turn import RunAgentTurn

from .test_api_agent_ask import NAME, REF, fake, rec, routed, stack  # noqa: F401
from .test_api_agent_confirm import decide

DRAFT = rec(calls=[("c1", "update_security", {"ref_id": REF, "borrower_name": "N001"})])
QUESTION = f"Rename the borrower on security {REF} to Rohan Kapadia"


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
    again = stack.ask("How many securities are there?", Role.OWNER)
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
    """A cloud port that takes `seconds` (on `sleep`'s clock), then times out or answers."""

    def __init__(self, seconds: float, script=None, *, times_out: bool = False, sleep=None) -> None:
        self.seconds, self.script, self.times_out, self.calls = seconds, script, times_out, 0
        self.sleep = sleep or time.sleep

    def complete(self, messages, tools=None):
        self.calls += 1
        self.sleep(self.seconds)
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
    """R = 120 s (so a call is capped at 40 s and a step starts before 60 s). Step 1 drafts the
    change at 50 s; step 2's first route stalls 40 s and times out; the fallback route would
    take another 40 s and end the turn at 130 s, past R. With one deadline for the turn it is
    never started: the answer comes in time, the slow route is not called and the draft is shown.

    The turn runs on a virtual clock that only a model call advances, so a busy machine cannot
    change which side of a deadline anything falls on."""
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ASK_ENABLED_ENV, "1")
    monkeypatch.setenv(config.REQUEST_TIMEOUT_ENV, "120")
    now = [1000.0]
    monkeypatch.setitem(RunAgentTurn.__init__.__kwdefaults__, "monotonic", lambda: now[0])
    script = fake(DRAFT, rec("Never reached."))

    class FirstThenStall(SlowPort):
        def complete(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                now[0] += 50
                return script.complete(messages, tools)
            now[0] += self.seconds
            raise LLMTimeoutError("took too long")

    luna = FirstThenStall(40)
    sol = SlowPort(40, fake(rec("Too late.")), sleep=lambda s: now.__setitem__(0, now[0] + s))
    stack.use(two_slow_routes(luna, sol))
    started = now[0]

    got = stack.ask(QUESTION, Role.OWNER)

    assert got.status_code == 200, got.text  # not the middleware's 504
    assert now[0] - started == 90 < 120  # the draft step and one stalled call, nothing more
    assert luna.calls == 2
    assert sol.calls == 0  # no more model calls, so no more spend
    body = got.json()
    assert body["outcome"] == "llm_error" and body["proposal"] is not None
    assert pending_reports(stack) == ["Pending"]  # the draft is on the card, not hidden
    cancelled = decide(stack, "cancel", body["turn_id"], body["proposal"]["row_version"])
    assert cancelled.status_code == 200


# ---- Q204 / N5: each person has their own daily share --------------------------------------------


def hosted(monkeypatch, *, person_cap: str | None = None) -> None:
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ASK_ENABLED_ENV, "1")
    if person_cap is not None:
        monkeypatch.setenv(config.ASK_PERSON_DAILY_CALL_CAP_ENV, person_cap)


def test_one_person_at_their_share_is_refused_while_another_person_still_asks(stack, monkeypatch):
    hosted(monkeypatch, person_cap="2")
    port = fake(*[rec("ok") for _ in range(10)])
    stack.use(routed(port, daily=50))

    owner = [stack.ask("How many securities?", Role.OWNER) for _ in range(3)]
    other = stack.ask("How many securities?", Role.BOOKKEEPER)

    assert [r.status_code for r in owner] == [200, 200, 429]
    assert owner[2].json()["code"] == "personal_limit_reached"
    assert int(owner[2].headers["retry-after"]) >= 1
    assert other.status_code == 200  # the bookkeeper's share is untouched
    assert len(port.requests) == 3  # the refused call was never made


def test_the_deployments_total_still_caps_everyone_and_says_so(stack, monkeypatch):
    hosted(monkeypatch, person_cap="5")
    stack.use(routed(fake(*[rec("ok") for _ in range(10)]), daily=2))

    first = stack.ask("How many securities?", Role.OWNER)
    second = stack.ask("How many securities?", Role.BOOKKEEPER)
    third = stack.ask("How many securities?", Role.VIEWER)

    assert (first.status_code, second.status_code) == (200, 200)
    assert third.status_code == 429 and third.json()["code"] == "daily_limit_reached"


def test_the_default_share_is_20_calls_and_the_setting_is_named(stack, monkeypatch):
    hosted(monkeypatch)  # no FINHIVE_ASK_PERSON_DAILY_CALL_CAP
    assert config.ASK_PERSON_DAILY_CALL_CAP_ENV == "FINHIVE_ASK_PERSON_DAILY_CALL_CAP"
    stack.use(routed(fake(*[rec("ok") for _ in range(30)]), daily=50))
    stack.app.state.ask_throttle = AskThrottle(per_user=100, per_client=100)  # not what is tested

    codes = [stack.ask("How many securities?", Role.OWNER).status_code for _ in range(21)]

    assert codes == [200] * 20 + [429]


def test_a_person_whose_share_ends_mid_turn_still_sees_the_draft_with_their_own_sentence(
    stack, monkeypatch
):
    hosted(monkeypatch, person_cap="1")
    stack.use(routed(fake(DRAFT, rec("Never sent.")), daily=50))

    got = stack.ask(QUESTION, Role.OWNER)

    assert got.status_code == 200
    body = got.json()
    assert body["outcome"] == "daily_cap_reached" and body["proposal"] is not None
    assert "You have used your calls for today" in body["answer"]


def test_outside_hosted_mode_there_is_no_personal_share(stack):
    stack.use(routed(fake(*[rec("ok") for _ in range(30)]), daily=50))
    assert [stack.ask("How many securities?").status_code for _ in range(25)] == [200] * 25
