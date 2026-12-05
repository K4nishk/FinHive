"""#85 review fix B1 (LLM06): a reply cannot be longer than the reservation.

The reservation assumes a reply of N tokens. Unless the request itself says
`max_tokens: N`, a provider may send 60,000, and every call in flight passes the
cap by that excess. One number, sent in every request and reserved by the router.
"""
from __future__ import annotations

import contextlib
import threading
from decimal import Decimal
from pathlib import Path

import pytest
from loan_manager.application.agent.llm_port import Completion, Usage
from loan_manager.application.agent.llm_router import (
    RESERVE_COMPLETION_TOKENS,
    SpendCapReachedError,
)
from loan_manager.infrastructure.database.models import Base, SpendBase
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.llm import pricing
from loan_manager.infrastructure.llm.request_body import build_request_body
from loan_manager.infrastructure.llm.router_factory import build_router
from loan_manager.infrastructure.llm.settings import (
    LLMSettings,
    RouterSettings,
    default_routes,
)
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from pydantic import ValidationError
from sqlalchemy.orm import sessionmaker

MSGS = [{"role": "user", "content": "hi"}]
FLAT = {
    "base_url": "https://openrouter.ai/api/v1", "model": "m", "api_key_env": "K",
    "temperature": 0.1, "max_steps": 6, "timeout_s": 60,
}


def _settings(**extra) -> LLMSettings:
    return LLMSettings(**{**FLAT, **extra})


# ── the setting and the request ────────────────────────────────────────────


def test_max_tokens_defaults_to_the_size_the_reservation_assumes() -> None:
    assert getattr(_settings(), "max_tokens", None) == RESERVE_COMPLETION_TOKENS == 2000


@pytest.mark.parametrize("bad", [0, -1])
def test_a_max_tokens_below_one_is_refused(bad) -> None:
    with pytest.raises(ValidationError):
        _settings(max_tokens=bad)


def test_every_request_body_carries_max_tokens() -> None:
    body = build_request_body(_settings(max_tokens=1234), MSGS)

    assert body.get("max_tokens") == 1234


def test_the_default_is_sent_when_the_settings_file_names_none() -> None:
    assert build_request_body(_settings(), MSGS).get("max_tokens") == 2000


# ── the router reserves what the request allows ────────────────────────────


class _Provider:
    """A stand-in for OpenAICompatClient: builds the body the real client would
    send, and answers the way a provider that honours `max_tokens` does."""

    wants = 60_000  # an illustrative reply size: an injected "repeat this"

    def __init__(self, settings: LLMSettings, api_key: str | None = None) -> None:
        self.settings = settings
        self.bodies: list[dict] = []

    def complete(self, messages, tools=None) -> Completion:
        body = build_request_body(self.settings, messages, tools)
        self.bodies.append(body)
        sent = min(self.wants, body.get("max_tokens", self.wants))
        return Completion(
            "ok", (), "length" if sent < self.wants else "stop", self.settings.model,
            Usage(20, sent, 1.0, None, None),
        )


class _Recording:
    """Builds every route's provider and keeps them."""

    def __init__(self) -> None:
        self.made: list[_Provider] = []

    def __call__(self, settings, api_key=None):
        provider = _Provider(settings, api_key)
        self.made.append(provider)
        return provider


class _SpyLedger:
    def __init__(self) -> None:
        self.reserved: list[Decimal] = []

    def month_to_date_usd(self) -> Decimal:
        return Decimal(0)

    recorded_usd = month_to_date_usd

    def reserve(self, turn_id, estimate, cap, daily_cap=None) -> str:
        self.reserved.append(estimate)
        return "r"

    def settle(self, reservation_id, actual) -> None:
        return None

    def end_turn(self, turn_id) -> None:
        return None


class _CompletionOnly:
    """Prices only the reply, a dollar per thousand tokens, so a reservation shows
    exactly how many reply tokens it assumed."""

    def estimate(self, model, prompt_tokens, completion_tokens):
        return Decimal(completion_tokens) / Decimal(1000)


def test_the_body_sent_and_the_reservation_use_the_same_reply_size() -> None:
    ledger, made = _SpyLedger(), _Recording()
    router = build_router(
        RouterSettings(routes=default_routes()), _settings(max_tokens=1234), ledger,
        client_factory=made, cost_estimator=_CompletionOnly(),
    )

    router.complete(MSGS)

    sent = made.made[0].bodies[0].get("max_tokens")
    assert sent == 1234
    assert ledger.reserved == [Decimal("1.234")]  # 1,234 reply tokens at $1 per 1,000


def test_every_route_sends_the_same_reply_size() -> None:
    made = _Recording()
    router = build_router(
        RouterSettings(routes=default_routes()), _settings(max_tokens=900), _SpyLedger(),
        client_factory=made,
    )

    router.complete(MSGS)
    router.complete(MSGS, step_up=True)

    assert [b.get("max_tokens") for p in made.made for b in p.bodies] == [900, 900]


# ── the probe: 60,000-token replies through the real wiring ────────────────


def test_long_replies_cannot_take_two_concurrent_turns_past_the_cap(tmp_path: Path) -> None:
    """The review's probe: $4.90 spent, two turns on the dear route, each reply
    60,000 tokens when nothing stops it. Each reserved about $0.02 and settled at
    $0.60: the month ended at $6.10."""
    engine = create_sqlite_engine(tmp_path / "ledger.db")
    Base.metadata.create_all(engine)
    SpendBase.metadata.create_all(engine)  # the spend file's table (Q38)
    meter = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False))
    meter.settle(meter.reserve("seed", Decimal("4.90"), Decimal("5")), Decimal("4.90"))
    router = build_router(
        RouterSettings(routes=default_routes()), _settings(), meter,
        client_factory=_Recording(),
    )
    start = threading.Barrier(2)

    def turn() -> None:
        view = router.with_gate(router._gate)
        start.wait()
        with contextlib.suppress(SpendCapReachedError):  # the cap may refuse the second
            view.complete(MSGS, step_up=True)

    threads = [threading.Thread(target=turn) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert meter.month_to_date_usd() <= Decimal("5.00")
    probe = pricing.cost_for("openai/gpt-6.1-sol", 20, 60_000)[0]
    assert probe is not None and probe > Decimal("0.5")  # the probe is real
    engine.dispose()
