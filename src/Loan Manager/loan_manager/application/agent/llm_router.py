"""Wave 0 contract: which model answers, and the masking gate in front of every model.

Target path: src/Loan Manager/loan_manager/application/agent/llm_router.py
Built by: lane F. Used by: the agent graph (lane F), the Laya judge and tracing (lane G).

Owner decisions (2026-12-01, ARB D-19 draft):
- GPT models answer first until the home box serves. After that the local model
  answers first and GPT is the fallback. This reverses D-18 section 5.
- gpt-6-luna is the default. GPT-6.1 Sol is the step-up (its OpenRouter id is
  checked on 2026-12-01 against openrouter.ai/api/v1/models: "openai/gpt-6.1-sol").
- All cloud calls go through OpenRouter (ARB D-4a).
- Names and amounts are masked before ANY model sees them, local models included.

Routing rules the implementation must keep:
1. `MaskingGate.check` runs before every route, local included. A failed check
   raises `MaskingViolation`, sends nothing, and never falls back.
2. Fallback happens only on LLMTimeoutError, LLMUnavailableError or LLMResponseError,
   in route order. `fallback_reason` holds the exception type name, never its text.
3. `step_up=True` starts at the STEP_UP route. The graph asks for it after a failed
   argument validation, or when the step count passes STEP_UP_AFTER_STEPS.
4. Setting `llm.allow_cloud = false` removes every cloud route. The tab then says
   the assistant is unavailable instead of falling back.
5. Every answer that a cloud route produced is labelled in the trace and in the UI.
7. (Q21) Every request sent to a cloud route counts one against `llm.daily_call_cap`
   (default 50), reserved with the monthly cost, under the same write lock, BEFORE it
   is sent. The day resets at midnight IST. At the cap a cloud route refuses with
   `DailyCapReachedError` and sends nothing; a local route is never counted.
6. (#85, LLM06) Every cloud call is priced and reserved against the monthly cap
   BEFORE it is sent, and settled at its real cost after. A call with no reported
   cost is charged at the model's configured price per token, and a cloud model
   with no configured price cannot be routed to. The estimator is required.

Settings block (data/settings.json):

    "llm": {
      "allow_cloud": true,
      "routes": [
        {"name": "home-box", "tier": "local", "enabled": false,
         "base_url": "http://<box>:8000/v1", "model": "<E2 spike winner>"},
        {"name": "openrouter-luna", "tier": "primary",
         "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6-luna",
         "api_key_env": "OPENROUTER_API_KEY"},
        {"name": "openrouter-sol", "tier": "step_up",
         "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6.1-sol",
         "api_key_env": "OPENROUTER_API_KEY"}
      ]
    }
"""
from __future__ import annotations

import copy
import json
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Protocol

from loan_manager.application.agent.grounding import raw_money_leak
from loan_manager.application.agent.llm_port import (
    Completion,
    LLMConfigError,
    LLMError,
    LLMPort,
    LLMResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from loan_manager.application.agent.tokeniser import (
    PlaintextLeakError,
    TokenBudgetExceededError,
    TokenMap,
    assert_no_plaintext,
)

STEP_UP_AFTER_STEPS = 4


class RouteTier(str, Enum):
    LOCAL = "local"  # the home box (vLLM); first once it serves
    PRIMARY = "primary"  # gpt-6-luna via OpenRouter
    STEP_UP = "step_up"  # GPT-6.1 Sol via OpenRouter


@dataclass(frozen=True)
class ModelRoute:
    name: str
    tier: RouteTier
    model: str
    port: LLMPort


@dataclass(frozen=True)
class RoutedCompletion:
    completion: Completion
    route: str  # the ModelRoute.name that answered
    tier: RouteTier
    fell_back: bool  # True when an earlier route failed first
    fallback_reason: str | None = None  # an exception type name only

    @property
    def from_cloud(self) -> bool:
        return self.tier is not RouteTier.LOCAL


class MaskingViolation(Exception):
    """A message about to leave the process still holds a raw amount or a
    protected name. Nothing was sent. The turn ends as BLOCKED_PLAINTEXT."""


class MaskingGate(Protocol):
    """Built on the existing checks: grounding.raw_money_leak and the
    protected-name index (GetProtectedNames / EntityIndex)."""

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None: ...


class LLMRouter(Protocol):
    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
        *,
        step_up: bool = False,
    ) -> RoutedCompletion: ...


# ---------------------------------------------------------------------------
# Implementation (lane F, issue #74)
# ---------------------------------------------------------------------------
logger = logging.getLogger(__name__)

# The only failures that move a request to the next route. Anything else
# (a config error, a masking failure, a bug) ends the call.
FALLBACK_ERRORS: tuple[type[LLMError], ...] = (
    LLMTimeoutError,
    LLMUnavailableError,
    LLMResponseError,
)

def _refused_by_the_gateway(exc: LLMError) -> bool:
    """True only for a failure that carries an HTTP error status: the gateway
    refused the request, so nothing was billed and the reservation settles at
    zero. A timeout, an unreadable reply and a connection that dropped with no
    status all leave the phase unknown (the provider may have done the work and
    billed it), so they keep their reservation at the estimate."""
    return isinstance(exc, LLMUnavailableError) and exc.status is not None

DEFAULT_MONTHLY_CAP_USD = Decimal("5")
DEFAULT_DAILY_CALL_CAP = 50
# India has no daylight saving, so a fixed offset is Asia/Kolkata exactly, and it needs
# no tz database (Windows has none unless `tzdata` is installed).
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def ist_day_window_utc(now: datetime) -> tuple[datetime, datetime]:
    """[start, end) of the IST calendar day that holds `now`, as naive UTC (the way the
    ledger stores `created_at`). `now` must carry a zone: a naive clock is a bug."""
    if now.tzinfo is None:
        raise ValueError("the daily cap needs a clock with a time zone")
    local = now.astimezone(IST)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)

    def to_utc(moment: datetime) -> datetime:
        return moment.astimezone(timezone.utc).replace(tzinfo=None)

    return to_utc(start), to_utc(start + timedelta(days=1))
CAP_WARN_FRACTION = Decimal("0.8")
# Marks a cost the router worked out itself because the provider reported none:
# the model's configured price per token times the call's token counts.
ESTIMATED_PRICE_VERSION = "estimated-configured-price"
# The reply size a call reserves against the cap. It is also the default of
# `LLMSettings.max_tokens`, which every request sends, so a provider cannot send
# a longer reply than the one that was reserved (one number, #85 review B1).
RESERVE_COMPLETION_TOKENS = 2000
# Deliberately low (English averages 4), to lean towards over-reserving. It is an
# estimate, not a bound: digit-heavy text can tokenise denser. Settlement covers
# the gap, and it is the only residual overshoot (review N4).
_CHARS_PER_TOKEN = 3
# A bare port (`RoutingLLM.single`) has no settings and so no price table. It is
# charged at the dearest rate the app configures (gpt-6.1-sol, 2026-12-01).
BARE_PORT_PROMPT_USD_PER_MTOK = Decimal("2.00")
BARE_PORT_COMPLETION_USD_PER_MTOK = Decimal("10.00")
_OPAQUE_ID_KEYS = frozenset({"id", "tool_call_id", "call_id"})


class NoRouteError(LLMError):
    """No route is left to try (cloud switched off, or every route disabled).
    Never a reason to fall back: there is nothing to fall back to."""


class CloudDisabledError(NoRouteError):
    """`llm.allow_cloud` is false and no local route can answer."""


class SpendCapReachedError(NoRouteError):
    """Month-to-date cloud spend, with this call's estimate, would pass
    `llm.monthly_cap_usd`. No cloud call is made."""


class DailyCapReachedError(SpendCapReachedError):
    """This call would be the one past `llm.daily_call_cap` for today (IST). No cloud
    call is made. A kind of spend-cap refusal, so a caller that only knows the monthly
    one still stops; the turn graph tells them apart and ends with its own outcome."""

    def __init__(self, message: str, cap: int | None = None) -> None:
        super().__init__(message)
        self.cap = cap


class PersonDailyCapReachedError(DailyCapReachedError):
    """The person who asked has used their share of today's calls (Q204). A kind of daily-cap
    refusal, so every caller that knows the deployment's daily cap stops too; the web tells them
    apart (`daily_cap_scope`) to say whose limit it was."""


@dataclass(frozen=True)
class PersonLimit:
    """Who a turn's calls are counted for, and how many a day they may use (hosted Ask FinHive).
    `user_id` is an id, never a name or an email."""

    user_id: str
    daily_calls: int


class SpendLedgerUnavailableError(NoRouteError):
    """The spend ledger could not be read or written, so the cap cannot be
    proved. No cloud call is made (fail towards spending less)."""


class UnpricedModelError(LLMConfigError):
    """A cloud route names a model with no configured price per token. It
    cannot be routed to: its cost could not be counted against the cap."""


class SpendMeter(Protocol):
    """Month-to-date cloud spend, read from the recorded turns (Usage.cost_usd)."""

    def month_to_date_usd(self) -> Decimal: ...


class NoSpendMeter:
    def month_to_date_usd(self) -> Decimal:
        return Decimal(0)


class CostEstimator(Protocol):
    """The configured price per token. `None` means the model has no price."""

    def estimate(
        self, model: str, prompt_tokens: int, completion_tokens: int
    ) -> Decimal | None: ...


class FlatRateEstimator:
    """One rate for every model. For a bare port, which has no price table."""

    def __init__(
        self,
        prompt_usd_per_mtok: Decimal = BARE_PORT_PROMPT_USD_PER_MTOK,
        completion_usd_per_mtok: Decimal = BARE_PORT_COMPLETION_USD_PER_MTOK,
    ) -> None:
        self._prompt = Decimal(prompt_usd_per_mtok)
        self._completion = Decimal(completion_usd_per_mtok)

    def estimate(self, model: str, prompt_tokens: int, completion_tokens: int) -> Decimal | None:
        total = prompt_tokens * self._prompt + completion_tokens * self._completion
        return (total / Decimal(1_000_000)).quantize(Decimal("0.000001"))


class SpendLedger(SpendMeter, Protocol):
    """A meter that also holds a reservation for each call before it is sent.

    `reserve` must check `month_to_date_usd() + estimate <= cap` and record the
    reservation as ONE atomic step, so that two turns, in two threads or in two
    processes sharing the ledger, cannot both pass the check on the same
    headroom. It raises `SpendCapReachedError` when the estimate does not fit.
    `settle` replaces the estimate with the real cost. A reservation counts
    toward `month_to_date_usd()` until the turn it belongs to is recorded, and
    not twice after that."""

    def recorded_usd(self) -> Decimal: ...

    def reserve(
        self,
        turn_id: str,
        estimate: Decimal,
        cap: Decimal,
        daily_cap: int | None = None,
        person: PersonLimit | None = None,
    ) -> str:
        """Also counts this request against `daily_cap` calls for the IST day, in the
        same step (None: no daily limit). Raises `DailyCapReachedError` at the limit.
        `person` (hosted Ask FinHive only, Q204) also counts it for that person and raises
        `PersonDailyCapReachedError` when they are at their own limit. A ledger not built to count
        per person (the desktop's spend file) ignores `person` and behaves as before."""
        ...

    def settle(self, reservation_id: str, actual: Decimal) -> None: ...

    def end_turn(self, turn_id: str) -> None: ...


class InProcessLedger:
    """A `SpendLedger` over a plain `SpendMeter`, shared by every turn of one
    router in this process. It holds the cap across THREADS only; two processes
    need a ledger in the shared database (`SqlAlchemySpendMeter`). Entries drop
    at `end_turn`, when a recording meter has taken the turn over. Over a
    `NoSpendMeter` nothing ever records them, so they are kept for the router's
    lifetime and the cap still holds across its turns."""

    def __init__(
        self,
        meter: SpendMeter,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._meter = meter
        self._now = now
        self._lock = threading.Lock()
        self._open: dict[str, tuple[str, Decimal]] = {}  # reservation -> (turn, amount)
        self._calls: dict[object, int] = {}  # IST day -> requests sent that day
        self._person_calls: dict[tuple[object, str], int] = {}  # (IST day, user id) -> requests

    def _in_flight(self) -> Decimal:
        return sum((amount for _turn, amount in self._open.values()), Decimal(0))

    def month_to_date_usd(self) -> Decimal:
        with self._lock:
            return self._meter.month_to_date_usd() + self._in_flight()

    def recorded_usd(self) -> Decimal:
        return self._meter.month_to_date_usd()

    def reserve(
        self,
        turn_id: str,
        estimate: Decimal,
        cap: Decimal,
        daily_cap: int | None = None,
        person: PersonLimit | None = None,
    ) -> str:
        with self._lock:
            day = ist_day_window_utc(self._now())[0]  # the IST day, named by its start
            if person is not None and (
                self._person_calls.get((day, person.user_id), 0) >= person.daily_calls
            ):
                raise PersonDailyCapReachedError(
                    "this person's daily call cap would be passed", person.daily_calls
                )
            if daily_cap is not None and self._calls.get(day, 0) >= daily_cap:
                raise DailyCapReachedError("the daily call cap would be passed", daily_cap)
            if self._meter.month_to_date_usd() + self._in_flight() + estimate > cap:
                raise SpendCapReachedError("the monthly cloud spending cap would be passed")
            self._calls = {day: self._calls.get(day, 0) + 1}  # older days are never read again
            if person is not None:
                key = (day, person.user_id)
                self._person_calls = {
                    k: n for k, n in self._person_calls.items() if k[0] == day
                } | {key: self._person_calls.get(key, 0) + 1}
            reservation = uuid.uuid4().hex
            self._open[reservation] = (turn_id, estimate)
            return reservation

    def settle(self, reservation_id: str, actual: Decimal) -> None:
        with self._lock:
            held = self._open.get(reservation_id)
            if held is not None:
                self._open[reservation_id] = (held[0], actual)

    def end_turn(self, turn_id: str) -> None:
        if isinstance(self._meter, NoSpendMeter):
            return  # no recording meter will ever take the turn over: keep its spend
        with self._lock:
            self._open = {k: v for k, v in self._open.items() if v[0] != turn_id}


@dataclass(frozen=True)
class SpendStatus:
    spent_usd: Decimal
    cap_usd: Decimal

    @property
    def fraction(self) -> Decimal:
        if self.cap_usd <= 0:
            return Decimal(1)
        return self.spent_usd / self.cap_usd

    @property
    def warn(self) -> bool:
        return CAP_WARN_FRACTION <= self.fraction < 1

    @property
    def reached(self) -> bool:
        return self.fraction >= 1


def _string_leaves(node: Any, key: str | None = None) -> Iterable[str]:
    if isinstance(node, Mapping):
        for k, v in node.items():
            yield from _string_leaves(v, str(k))
    elif isinstance(node, (list, tuple)):
        for v in node:
            yield from _string_leaves(v, key)
    elif isinstance(node, str) and key not in _OPAQUE_ID_KEYS:
        yield node


class RawMoneyGate:
    """Refuses any string leaf that renders a raw money amount. Needs no
    conversation, so it is the gate of last resort for a router with none."""

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None:
        for leaf in _string_leaves(list(messages)):
            if raw_money_leak(leaf):
                raise MaskingViolation("a raw amount is in the outbound messages")


class TokenMapGate:
    """The full per-conversation check: the protected-name index and every issued
    token's text (`assert_no_plaintext`) plus the raw-money scan."""

    def __init__(self, token_map: TokenMap) -> None:
        self._token_map = token_map
        self._money = RawMoneyGate()

    def check(self, messages: Sequence[Mapping[str, Any]]) -> None:
        self._money.check(messages)
        try:
            assert_no_plaintext({"messages": list(messages)}, self._token_map)
        except TokenBudgetExceededError:
            raise
        except PlaintextLeakError as exc:
            raise MaskingViolation("a name or amount is in the outbound messages") from exc


def _ordered(routes: Sequence[ModelRoute], step_up: bool) -> list[ModelRoute]:
    if not step_up:
        return list(routes)
    first = [r for r in routes if r.tier is RouteTier.STEP_UP]
    return first + [r for r in routes if r.tier is not RouteTier.STEP_UP]


class RoutingLLM:
    """The implementation of `LLMRouter`. Route order is the settings order.

    Every cloud call is priced and reserved against the monthly cap BEFORE it is
    sent, and settled at its real cost after. The estimator is required: a cloud
    model with no configured price cannot be routed to, so building the router
    fails, and so would routing to it.

    `with_gate` returns a per-turn view that shares the routes and the ledger but
    owns its gate, so one conversation's token map never checks another's
    messages."""

    def __init__(
        self,
        routes: Sequence[ModelRoute],
        *,
        cost_estimator: CostEstimator,
        gate: MaskingGate | None = None,
        allow_cloud: bool = True,
        cap_usd: Decimal = DEFAULT_MONTHLY_CAP_USD,
        daily_call_cap: int = DEFAULT_DAILY_CALL_CAP,
        meter: SpendMeter | SpendLedger,
        reserve_completion_tokens: int = RESERVE_COMPLETION_TOKENS,
        on_cap_hit: Callable[[str], None] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if daily_call_cap < 1:
            raise LLMConfigError("llm.daily_call_cap must be at least 1")
        self._all_routes = tuple(routes)
        self._gate: MaskingGate = gate or RawMoneyGate()
        self._allow_cloud = allow_cloud
        self._cap = Decimal(cap_usd)
        self._daily_cap = int(daily_call_cap)
        self._on_cap_hit = on_cap_hit
        self._estimator = cost_estimator
        self._reply_tokens = reserve_completion_tokens
        self._has_meter = not isinstance(meter, NoSpendMeter)
        self._ledger: SpendLedger = (
            meter  # type: ignore[assignment]
            if hasattr(meter, "reserve") and hasattr(meter, "settle")
            else InProcessLedger(meter, now=now)
        )
        self._turn_id = uuid.uuid4().hex
        # The latest moment (on `_clock`) a model call may START, set per turn by `with_gate`.
        # None: no limit (the desktop, and a bare router).
        self._start_by: float | None = None
        self._clock: Callable[[], float] = time.monotonic
        # Whose calls this turn's view counts (hosted Ask FinHive, Q204); None: nobody's.
        self._person: PersonLimit | None = None
        # Whose limit the last daily-cap refusal of this view was: "person" or "deployment".
        self.daily_cap_scope: str | None = None
        if allow_cloud:
            for route in self._all_routes:
                if route.tier is not RouteTier.LOCAL and self._price(route, 0, 0) is None:
                    raise UnpricedModelError(f"model {route.model!r} has no configured price")

    @classmethod
    def single(
        cls,
        port: LLMPort,
        name: str = "default",
        *,
        cost_estimator: CostEstimator | None = None,
        meter: SpendMeter | SpendLedger | None = None,
    ) -> RoutingLLM:
        """One cloud-tier route over `port` (tests, and callers with no settings).
        With no estimator given it is charged the flat dearest rate. With no meter
        it keeps its own spend in memory (`NoSpendMeter`)."""
        return cls(
            [ModelRoute(name, RouteTier.PRIMARY, name, port)],
            cost_estimator=cost_estimator or FlatRateEstimator(),
            meter=meter or NoSpendMeter(),
        )

    @property
    def daily_call_cap(self) -> int:
        return self._daily_cap

    def _cap_hit(self, name: str) -> None:
        """Tell the metrics sink a cap refused a call: a count, nothing else. Never raises."""
        if self._on_cap_hit is not None:
            try:
                self._on_cap_hit(name)
            except Exception as exc:  # noqa: BLE001 - metrics must never stop a refusal
                logger.warning("cap-hit metric not recorded: %s", type(exc).__name__)

    def with_gate(
        self,
        gate: MaskingGate,
        *,
        start_calls_before: float | None = None,
        clock: Callable[[], float] | None = None,
        person: PersonLimit | None = None,
    ) -> RoutingLLM:
        """A per-turn view. `start_calls_before` (hosted mode, C3 S2) is the moment on `clock`
        after which this view starts no model call at all, a fallback route included: a call that
        starts before it ends within one call's cap after it, so the whole turn stays inside the
        request's limit, whatever the number of routes. `person` (hosted Ask FinHive, Q204) also
        counts every call of the view for that person, against their own daily limit."""
        view = copy.copy(self)
        view._gate = gate
        view._turn_id = uuid.uuid4().hex
        view._start_by = start_calls_before
        view._person = person
        view.daily_cap_scope = None
        if clock is not None:
            view._clock = clock
        return view

    def bind_turn(self, turn_id: str) -> RoutingLLM:
        """Name this view's turn by the id the recorder will store, so the ledger
        and the recorded turn are one entry, never two."""
        self._turn_id = turn_id
        return self

    def end_turn(self) -> None:
        self._ledger.end_turn(self._turn_id)

    @property
    def has_meter(self) -> bool:
        return self._has_meter

    def recorded_spend_status(self) -> SpendStatus:
        """Month-to-date from the recorded turns alone. Read it after the turn
        is recorded: adding this turn's own spend as well would count it twice."""
        return SpendStatus(self._ledger.recorded_usd(), self._cap)

    def spend_status(self) -> SpendStatus:
        return SpendStatus(self._ledger.month_to_date_usd(), self._cap)

    def _price(self, route: ModelRoute, prompt: int, completion: int) -> Decimal | None:
        return self._estimator.estimate(route.model, prompt, completion)

    def _usable(self, step_up: bool) -> list[ModelRoute]:
        routes = _ordered(self._all_routes, step_up)
        if not self._allow_cloud:
            routes = [r for r in routes if r.tier is RouteTier.LOCAL]
            if not routes:
                raise CloudDisabledError("llm.allow_cloud is off and no local route is enabled")
        elif self.spend_status().reached:
            routes = [r for r in routes if r.tier is RouteTier.LOCAL]
            if not routes:
                raise SpendCapReachedError("the monthly cloud spending cap is reached")
        if not routes:
            raise NoRouteError("no model route is enabled")
        return routes

    @staticmethod
    def _prompt_tokens(messages: Sequence[Mapping[str, Any]], tools: Any) -> int:
        body = json.dumps([list(messages), list(tools or ())], default=str, ensure_ascii=False)
        return max(1, math.ceil(len(body) / _CHARS_PER_TOKEN))

    def _reserve(
        self, route: ModelRoute, messages: Sequence[Mapping[str, Any]], tools: Any
    ) -> tuple[str, Decimal, int]:
        prompt = self._prompt_tokens(messages, tools)
        estimate = self._price(route, prompt, self._reply_tokens)
        if estimate is None:
            raise UnpricedModelError(f"model {route.model!r} has no configured price")
        if self._person is None:  # the desktop and any other ledger: the call as it always was
            reservation = self._ledger.reserve(
                self._turn_id, estimate, self._cap, daily_cap=self._daily_cap
            )
        else:
            reservation = self._ledger.reserve(
                self._turn_id, estimate, self._cap, daily_cap=self._daily_cap, person=self._person
            )
        return reservation, estimate, prompt

    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
        *,
        step_up: bool = False,
    ) -> RoutedCompletion:
        routes = self._usable(step_up)
        failure: LLMError | None = None
        daily_hit: DailyCapReachedError | None = None
        monthly_hit: SpendCapReachedError | None = None
        for route in routes:
            if self._start_by is not None and self._clock() >= self._start_by:
                # The turn's time for model calls is used up (C3 S2): no fallback route is
                # tried and nothing more is reserved or sent. The earlier route's failure, if
                # there was one, is the answer; else it is a timeout, which ends the turn.
                failure = failure or LLMTimeoutError("the turn's time for model calls is used up")
                break
            # Before every route, the local one included. A violation leaves
            # the process with nothing sent and is never a reason to fall back.
            self._gate.check(messages)
            reservation: str | None = None
            estimate = Decimal(0)
            prompt_estimate = 0
            if route.tier is not RouteTier.LOCAL:
                if daily_hit is not None:
                    continue  # today's calls are used up: only a local route can answer
                try:
                    reservation, estimate, prompt_estimate = self._reserve(route, messages, tools)
                except DailyCapReachedError as exc:
                    daily_hit = exc
                    personal = isinstance(exc, PersonDailyCapReachedError)
                    self.daily_cap_scope = "person" if personal else "deployment"
                    self._cap_hit("person_daily_call_cap" if personal else "daily_call_cap")
                    continue  # nothing was sent; a later local route may still answer
                except SpendCapReachedError as exc:
                    monthly_hit = exc  # reached by an earlier attempt, or by another turn
                    break
            try:
                completion = route.port.complete(messages, tools)
            except FALLBACK_ERRORS as exc:
                failure = exc
                if reservation is not None and _refused_by_the_gateway(exc):
                    self._ledger.settle(reservation, Decimal(0))
                logger.warning("model route %s failed: %s", route.name, type(exc).__name__)
                continue
            completion = self._priced(route, completion, estimate, prompt_estimate)
            if reservation is not None:
                self._ledger.settle(reservation, completion.usage.cost_usd or Decimal(0))
            return RoutedCompletion(
                completion=completion,
                route=route.name,
                tier=route.tier,
                fell_back=failure is not None,
                fallback_reason=type(failure).__name__ if failure is not None else None,
            )
        # A cap that refused the last route is why nothing answered, and a retry cannot help
        # until it resets, so it outranks the earlier route's failure (review S1).
        if daily_hit is not None:
            raise daily_hit
        if monthly_hit is not None:
            raise monthly_hit
        if failure is not None:
            raise failure
        raise SpendCapReachedError("the monthly cloud spending cap is reached")

    def _priced(
        self, route: ModelRoute, completion: Completion, estimate: Decimal, prompt_estimate: int
    ) -> Completion:
        """Fill an unreported cost so the recorded turn and the cap never see
        "unknown" as free. A local call costs 0. A cloud call with no reported
        cost is charged at the model's configured price per token, from its
        token counts; a count the provider left out is replaced by the size
        that was reserved, and with no counts at all the reservation stands."""
        usage = completion.usage
        if usage.cost_usd is not None:
            return completion
        if route.tier is RouteTier.LOCAL:
            return replace(completion, usage=replace(usage, cost_usd=Decimal(0)))
        prompt = usage.prompt_tokens if usage.prompt_tokens is not None else prompt_estimate
        out = (
            usage.completion_tokens
            if usage.completion_tokens is not None
            else self._reply_tokens
        )
        charged = self._price(route, prompt, out)
        if charged is None or (usage.prompt_tokens is None and usage.completion_tokens is None):
            charged = estimate  # no counts to price: the reservation is the charge
        return replace(
            completion,
            usage=replace(usage, cost_usd=charged, price_version=ESTIMATED_PRICE_VERSION),
        )
