"""Lane ASK-WEB (Q197), slice 1: `POST /api/agent/turns`, Ask FinHive on the web.

Real app, real Container on a throwaway ledger, real sign-in, the REAL turn graph (tokeniser,
masking gate, role gate, caps). Only the model is faked: `RecordedFakeLLM` answers from a script
and records every request body, so no test makes a live model call or needs a key. The names and
amounts here are fake NPI that must never reach a log line or an error body.
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.api.ask_service import AskService, seconds_until_the_daily_cap_resets
from finhive_app.api.ask_throttle import AskThrottle
from finhive_app.application.agent.graph.turn_graph import OUTCOME_TEXT
from finhive_app.application.agent.llm_router import (
    FlatRateEstimator,
    ModelRoute,
    NoSpendMeter,
    RouteTier,
    RoutingLLM,
)
from finhive_app.application.agent.trace import TurnOutcome
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.container import Container
from finhive_app.domain.entities.security import Security
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.reference_id import ReferenceId
from finhive_app.domain.value_objects.status import SecurityStatus
from finhive_app.infrastructure.database.models import AgentTurnModel, ReportModel
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.llm.fake import RecordedFakeLLM
from finhive_app.infrastructure.llm.settings import LLMSettings

NAME = "zorbaxquill"  # fake NPI
DEPOSITOR = "wendelmarsh"
GROUP = "grpvermillion"
AMOUNT = 7654321
REF = "2026_05_001"
TODAY = date(2026, 6, 1)
URL = "/api/agent/turns"
STATUS_URL = "/api/agent/status"
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
CHANGE = f"Please extend security {REF} by 3 months at 12 percent"


def settings() -> LLMSettings:
    return LLMSettings(
        base_url="https://openrouter.ai/api/v1", model="recorded/ask-web",
        api_key_env="OPENROUTER_API_KEY", temperature=0.1, max_steps=6, timeout_s=60,
    )


def rec(content: str | None = None, calls: list[tuple[str, str, Any]] | None = None) -> dict:
    tool_calls = [
        {"id": cid, "name": name, "arguments": json.dumps(args)} for cid, name, args in calls or []
    ]
    return {
        "content": content,
        "tool_calls": tool_calls,
        "finish_reason": "tool_calls" if tool_calls else "stop",
        "model": "recorded/ask-web",
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "latency_ms": 1.0,
                  "cost_usd": None, "price_version": None},
    }


EXTEND_CALL = rec(calls=[("c1", "extend_security", {"ref_id": REF, "months": 3, "rate": 12})])


def fake(*recordings: dict) -> RecordedFakeLLM:
    return RecordedFakeLLM(list(recordings), settings())


def routed(port: Any, *, daily: int = 50, cap_usd: str = "5") -> RoutingLLM:
    """A real router (so the real caps) over a fake port."""
    return RoutingLLM(
        [ModelRoute("test", RouteTier.PRIMARY, "recorded/ask-web", port)],
        cost_estimator=FlatRateEstimator(),
        meter=NoSpendMeter(),
        cap_usd=Decimal(cap_usd),
        daily_call_cap=daily,
    )


def tool_names(body: dict) -> set[str]:
    return {t["function"]["name"] for t in body.get("tools") or []}


@pytest.fixture
def stack(monkeypatch):
    monkeypatch.delenv(config.HOSTED_ENV, raising=False)
    monkeypatch.delenv(config.ASK_ENABLED_ENV, raising=False)
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()  # as at a real start: its own key, made before anything is stored
    container.clock = FixedClock(TODAY)
    provider = container.identity_provider()
    passwords, user_ids = {}, {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        user_ids[role] = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(user_ids[role], "org-1", "Test Org", role, True))
    with container.get_uow() as uow:
        uow.securities.add(
            Security(
                id=None, reference_id=ReferenceId(REF), borrower_name=NAME, borrower_group=GROUP,
                depositor_name=DEPOSITOR, depositor_group=None, amount=Money(AMOUNT),
                giving_date=date(2026, 1, 1), due_period=None, due_date=date(2026, 4, 1),
                status=SecurityStatus.OVERDUE, is_active=True,
                created_at=datetime(2026, 1, 1), updated_at=datetime(2026, 1, 1),
            )
        )
        uow.commit()
    app = create_app(container, extra_routers=service_routers())
    s = SimpleNamespace(container=container, app=app, user_ids=user_ids)
    s.client = TestClient(app, raise_server_exceptions=False)
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    s.use = lambda llm: setattr(app.state, "ask_service", AskService(container, llm=llm))
    s.ask = lambda text, role=Role.OWNER: s.client.post(
        URL, json={"question": text}, headers=s.auth(role)
    )

    def reports() -> list[tuple[str, str]]:
        with DatabaseSession.get_session() as session:
            return [(r.report_id, r.status) for r in session.query(ReportModel).all()]

    s.reports = reports
    yield s
    container.shutdown()


# ---- an answer, and a turn id the feedback route accepts ------------------------------------


@pytest.mark.parametrize("role", list(Role))
def test_every_role_gets_an_answer_and_a_turn_id_it_can_rate(stack, role):
    stack.use(fake(rec("There is one security in the book.")))

    got = stack.ask("How many securities are there?", role)

    assert got.status_code == 200
    body = got.json()
    assert body["outcome"] == "answered"
    assert body["answer"] == "There is one security in the book."
    assert body["proposal"] is None and body["can_confirm"] is False
    rated = stack.client.post(
        f"{URL}/{body['turn_id']}/feedback", json={"rating": "up"}, headers=stack.auth(role)
    )
    assert rated.status_code == 204


def test_the_turn_is_stored_as_the_desktop_stores_it_and_asked_by_the_caller(stack):
    stack.use(fake(rec("Fine.")))

    turn_id = stack.ask("How many securities are there?", Role.BOOKKEEPER).json()["turn_id"]

    with DatabaseSession.get_session() as session:
        row = session.get(AgentTurnModel, turn_id)
        assert row.asked_by == stack.user_ids[Role.BOOKKEEPER]
        assert row.user_message == "How many securities are there?"  # decrypted on read
        assert row.outcome == "answered"


def test_an_unsigned_request_is_401_and_a_bad_body_is_422_without_echo(stack):
    assert stack.client.post(URL, json={"question": "hi"}).status_code == 401

    for body in ({}, {"question": ""}, {"question": "x" * 2001}, {"question": "a", "extra": 1}):
        got = stack.client.post(URL, json=body, headers=stack.auth())
        assert got.status_code == 422
    leaked = stack.client.post(URL, json={"question": NAME, "extra": 1}, headers=stack.auth())
    assert NAME not in leaked.text


# ---- per-role tool list ------------------------------------------------------------------


def test_a_viewer_is_offered_no_change_tool_even_when_asking_for_a_change(stack):
    port = fake(rec("I can only answer questions."))
    stack.use(port)

    got = stack.ask(CHANGE, Role.VIEWER)

    assert got.status_code == 200
    assert tool_names(port.requests[0]).isdisjoint(
        {"extend_security", "create_security", "update_security"}
    )
    assert "query_securities" in tool_names(port.requests[0])  # answers stay available


def test_a_viewer_whose_model_calls_a_change_tool_anyway_changes_nothing(stack):
    stack.use(fake(EXTEND_CALL, rec("Done.")))

    got = stack.ask(CHANGE, Role.VIEWER)

    assert got.status_code == 200
    assert got.json()["proposal"] is None
    assert stack.reports() == []


def test_a_bookkeeper_and_the_owner_are_offered_the_change_tools(stack):
    for role in (Role.BOOKKEEPER, Role.OWNER):
        port = fake(rec("Noted."))
        stack.use(port)
        stack.ask(CHANGE, role)
        assert {"extend_security", "create_security", "update_security"} <= tool_names(
            port.requests[0]
        )


# ---- not set up: no key, and the hosted switch ------------------------------------------


def test_no_key_is_a_plain_503_and_nothing_crashes(stack, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    got = stack.ask("How many securities are there?")

    assert got.status_code == 503
    assert got.json()["code"] == "ask_not_set_up"
    assert got.headers["content-type"].startswith("application/problem+json")
    assert "OPENROUTER" not in got.text


def test_the_status_says_there_is_no_key_before_any_question(stack, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    for role in Role:
        got = stack.client.get(STATUS_URL, headers=stack.auth(role))
        assert (got.status_code, got.json()) == (200, {"set_up": False})


def test_the_status_is_set_up_with_a_key_and_makes_no_model_call(stack):
    port = fake(rec("Never sent."))
    stack.use(port)

    got = stack.client.get(STATUS_URL, headers=stack.auth(Role.VIEWER))

    assert (got.status_code, got.json()) == (200, {"set_up": True})
    assert port.requests == []


def test_the_status_never_shows_the_key(stack, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "made-up-value-for-this-test")

    got = stack.client.get(STATUS_URL, headers=stack.auth())

    assert got.json() == {"set_up": True}


def test_the_status_needs_a_sign_in(stack):
    assert stack.client.get(STATUS_URL).status_code == 401


def test_the_status_is_not_set_up_when_the_hosted_switch_is_off(stack, monkeypatch):
    stack.use(fake(rec("Never sent.")))
    monkeypatch.setenv(config.HOSTED_ENV, "1")

    assert stack.client.get(STATUS_URL, headers=stack.auth()).json() == {"set_up": False}


def test_hosted_without_the_switch_is_503_and_makes_no_model_call(stack, monkeypatch):
    port = fake(rec("Never sent."))
    stack.use(port)
    monkeypatch.setenv(config.HOSTED_ENV, "1")

    got = stack.ask("How many securities are there?")

    assert got.status_code == 503 and got.json()["code"] == "ask_not_set_up"
    assert port.requests == []


def test_hosted_with_the_switch_on_runs(stack, monkeypatch):
    stack.use(fake(rec("Fine.")))
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ASK_ENABLED_ENV, "1")

    assert stack.ask("How many securities are there?").status_code == 200


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({}, True),  # a PC: the key is the only switch
        ({config.HOSTED_ENV: "1"}, False),
        ({config.HOSTED_ENV: "1", config.ASK_ENABLED_ENV: "0"}, False),
        ({config.HOSTED_ENV: "1", config.ASK_ENABLED_ENV: "true"}, False),  # exactly "1"
        ({config.HOSTED_ENV: "1", config.ASK_ENABLED_ENV: "1"}, True),
        ({config.HOSTED_ENV: "1", "FINHIVE_DEMO_EPHEMERAL": "1"}, False),  # the demo stays off
        (
            {config.HOSTED_ENV: "1", "FINHIVE_DEMO_EPHEMERAL": "1", config.ASK_ENABLED_ENV: "1"},
            True,
        ),
    ],
)
def test_the_switch(env, enabled):
    assert config.ask_enabled(env) is enabled


@pytest.mark.parametrize(
    ("raw", "cap"),
    [("20", 20), ("1", 1), ("1000", 1000), ("0", None), ("1001", None), ("", None),
     ("12.5", None), ("-3", None), ("ten", None), ("²", None)],
)
def test_the_daily_cap_setting_is_a_whole_number_or_ignored(raw, cap):
    assert config.ask_daily_call_cap({config.ASK_DAILY_CALL_CAP_ENV: raw}) == cap


# ---- the caps ------------------------------------------------------------------------------


def test_the_daily_cap_refuses_with_429_before_the_call_is_made(stack):
    port = fake(rec("One."), rec("Never sent."))
    stack.use(routed(port, daily=1))

    first = stack.ask("How many securities are there?")
    second = stack.ask("How many securities are there?")

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["code"] == "daily_limit_reached"
    assert int(second.headers["retry-after"]) >= 1
    assert len(port.requests) == 1  # the refused call was counted, and never made


def test_the_monthly_cap_refuses_with_429_before_the_call_is_made(stack):
    port = fake(rec("Never sent."))
    stack.use(routed(port, cap_usd="0"))

    got = stack.ask("How many securities are there?")

    assert got.status_code == 429 and got.json()["code"] == "monthly_limit_reached"
    assert port.requests == []


def test_the_service_counts_in_the_container_spend_meter_not_in_memory(stack, monkeypatch):
    """T5: on a server database the daily count lives in the ledger, so a restart does not reset
    it. The web builds its router over `container.get_spend_meter()`, the same meter the desktop's
    cap uses, and never over a meter of its own."""
    from finhive_app.infrastructure.llm import router_factory

    seen: dict[str, Any] = {}
    sentinel = NoSpendMeter()
    monkeypatch.setenv("OPENROUTER_API_KEY", "not-a-real-key-" + secrets.token_hex(8))
    monkeypatch.setattr(stack.container, "get_spend_meter", lambda: sentinel)
    real_build = router_factory.build_router

    def spy(router, base, meter, **kw):
        seen["meter"] = meter
        return real_build(router, base, meter, **kw)

    monkeypatch.setattr(router_factory, "build_router", spy)

    AskService(stack.container)._turn_runner()

    assert seen["meter"] is sentinel


def test_the_daily_cap_setting_reaches_the_router(stack, monkeypatch):
    from finhive_app.api import ask_service

    monkeypatch.setenv(config.ASK_DAILY_CALL_CAP_ENV, "7")

    router, _base = ask_service._router_settings()

    assert router.daily_call_cap == 7


def test_the_reset_is_the_next_ist_midnight():
    from datetime import timezone

    now = datetime(2026, 12, 18, 18, 29, 0, tzinfo=timezone.utc)  # 23:59:00 IST
    assert seconds_until_the_daily_cap_resets(now) == 60


# ---- failures --------------------------------------------------------------------------------


def test_a_model_outage_is_a_503_with_a_fixed_body(stack):
    from finhive_app.application.agent.llm_port import LLMUnavailableError

    class Down:
        def complete(self, messages, tools=None):
            raise LLMUnavailableError(f"{NAME} {AMOUNT} down", status=503)

    stack.use(Down())

    got = stack.ask("How many securities are there?")

    assert got.status_code == 503 and got.json()["code"] == "ask_unavailable"
    assert NAME not in got.text and str(AMOUNT) not in got.text


def test_a_turn_that_does_not_answer_shows_fixed_text_and_makes_no_model_call(stack):
    port = fake(rec(f"{NAME} owes {AMOUNT}"))
    stack.use(port)

    got = stack.ask("What does B001 owe?")  # a typed code: the tokeniser refuses it at the door

    assert got.status_code == 200
    body = got.json()
    assert body["outcome"] == "unknown_token"
    assert body["answer"] == OUTCOME_TEXT[TurnOutcome.UNKNOWN_TOKEN]
    assert port.requests == []


# ---- nothing sensitive is logged or sent in clear -------------------------------------------


def test_no_question_answer_name_or_key_reaches_a_log_line_or_an_error_body(
    stack, monkeypatch, caplog
):
    key = "not-a-real-key-" + secrets.token_hex(8)
    monkeypatch.setenv("OPENROUTER_API_KEY", key)
    port = fake(rec(f"{NAME} owes {AMOUNT}."))
    stack.use(port)
    caplog.set_level(logging.DEBUG)

    stack.ask(f"What does {NAME} owe? Is it more than {AMOUNT}?")
    stack.ask("How many securities?", Role.VIEWER)  # a second, different turn
    stack.use(fake())  # an exhausted fake: the model fails
    failed = stack.ask(f"And {DEPOSITOR}?")

    for secret in (NAME, DEPOSITOR, str(AMOUNT), key):
        assert secret not in caplog.text
        assert secret not in failed.text
    # the question left only as a token, never in clear (the desktop's masking gate)
    sent = json.dumps(port.requests)
    assert NAME not in sent and str(AMOUNT) not in sent


# ---- the hosted rate limit ---------------------------------------------------------------------


def test_the_throttle_paces_one_person_and_one_client():
    clock = [0.0]
    throttle = AskThrottle(per_user=2, per_client=3, window_seconds=60, now=lambda: clock[0])

    assert throttle.begin("u1", "1.2.3.4") is None
    assert throttle.begin("u1", "1.2.3.4") is None
    assert throttle.begin("u1", "1.2.3.4") == 60  # u1 is at its limit; the refusal counts nothing
    assert throttle.begin("u2", "1.2.3.4") is None  # the client's third
    assert throttle.begin("u3", "1.2.3.4") == 60  # the client is at its limit
    assert throttle.begin("u3", "5.6.7.8") is None  # another address is untouched
    clock[0] = 61.0
    assert throttle.begin("u1", "1.2.3.4") is None  # the window slid


def test_the_throttle_keeps_a_bounded_number_of_keys():
    throttle = AskThrottle(max_keys=4)
    for n in range(50):
        throttle.begin(f"u{n}", f"10.0.0.{n}")
    assert len(throttle._seen) <= 4


def test_a_hosted_burst_gets_429_with_retry_after_and_no_model_call(stack, monkeypatch):
    port = fake(*[rec("ok") for _ in range(10)])
    stack.use(port)
    stack.app.state.ask_throttle = AskThrottle(per_user=2, per_client=50)
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.setenv(config.ASK_ENABLED_ENV, "1")

    codes = [stack.ask("How many securities?").status_code for _ in range(3)]

    assert codes == [200, 200, 429]
    refused = stack.ask("How many securities?")
    assert refused.json()["code"] == "rate_limited"
    assert int(refused.headers["retry-after"]) >= 1
    assert len(port.requests) == 2


def test_off_hosted_mode_there_is_no_rate_limit(stack):
    port = fake(*[rec("ok") for _ in range(10)])
    stack.use(port)
    stack.app.state.ask_throttle = AskThrottle(per_user=1, per_client=1)

    assert [stack.ask("How many securities?").status_code for _ in range(3)] == [200, 200, 200]


def test_rating_a_real_turn_moves_the_health_thumbs_count(stack):
    """The real graph, recorder, store and health query: the turn the web route ran is the turn
    the thumbs lands on. Moved from the desktop's tab test when the desktop went (Q208)."""
    from finhive_app.infrastructure.repositories.sqlalchemy_metrics_store import (
        SqlAlchemyMetricsStore,
    )

    stack.use(fake(rec("Fine.")))
    body = stack.ask("How many securities are there?").json()
    metrics = SqlAlchemyMetricsStore(DatabaseSession.get_session)
    since = datetime(2000, 1, 1)
    before = metrics.feedback_counts(since)
    assert (before.up, before.down) == (0, 0)

    rated = stack.client.post(
        f"{URL}/{body['turn_id']}/feedback", json={"rating": "down"}, headers=stack.auth()
    )

    assert rated.status_code == 204
    after = metrics.feedback_counts(since)
    assert (after.up, after.down) == (0, 1)


# ---- a PAN never reaches the model (lane h2) -------------------------------------------------


@pytest.mark.parametrize(
    "typed", ["ABCPD1234E", "abcpd1234e", "PAN:ABCPD1234E.", "x_ABCPD1234E", "ABCPD\u200b1234E"]
    + ["ABCPD 1234 E", "ABCPD-1234-E", "abcpd 1234 e", "ABCPD/1234E", "A B C P D 1 2 3 4 E"],
)
def test_a_typed_pan_is_sent_as_a_token_and_comes_back_in_the_answer(stack, typed):
    port = fake(rec("I cannot look up N001."))
    stack.use(port)

    got = stack.ask(f"Whose is {typed} please")

    assert got.json()["outcome"] == "answered"
    sent = json.dumps(port.requests).lower()
    assert "abcpd" not in sent and "1234" not in sent and "a b c" not in sent
    assert "N001" in port.requests[0]["messages"][-1]["content"]
    assert typed.strip(".").removeprefix("PAN:").removeprefix("x_") in got.json()["answer"]


@pytest.mark.parametrize("typed", ["since March 2026 a lot was given", "in March 2026 I gave more"])
def test_a_month_and_a_year_before_a_short_word_is_not_a_pan(stack, typed):
    port = fake(rec("Noted."))
    stack.use(port)
    assert stack.ask(f"How many {typed}").json()["outcome"] == "answered"
    assert "2026" in port.requests[0]["messages"][-1]["content"]


def test_a_pan_the_model_writes_is_not_sent_back_to_it(stack):
    port = fake(
        rec("Looking up ABCPD1234E.", [("c1", "get_current_context", {})]), rec("Never sent.")
    )
    stack.use(port)

    got = stack.ask("How many securities are there?")

    assert got.json()["outcome"] == "blocked_plaintext"
    assert len(port.requests) == 1
