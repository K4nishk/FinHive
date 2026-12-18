"""The 504 ends the answer, not the work, so the work is bounded below it (C2 review S2).

In hosted mode, with the request limit R (default 120 s): one model call may take at most R/3,
an agent turn starts no new step after R/2, and a Postgres statement stops after 0.9 R. Outside
hosted mode none of this applies. The statement timeout on a real server is in
`tests/integration/test_statement_timeout_on_postgres.py`; the sync-route behaviour is in
`tests/api/test_api_hosted_cost_limits.py`.
"""

from __future__ import annotations

import pytest
from loan_manager import config
from loan_manager.application.agent.trace import TurnOutcome
from loan_manager.infrastructure.llm.router_factory import build_router
from loan_manager.infrastructure.llm.settings import LLMSettings, RouterSettings, default_routes

from tests.unit.application.agent.test_run_agent_turn import (
    _distinct_call,
    _rec,
    make_rig,
)

HOSTED = {config.HOSTED_ENV: "1"}


def _env(**extra: str) -> dict[str, str]:
    return {**HOSTED, **extra}


# ---- the three limits are shares of the request limit ---------------------------------------


def test_the_work_limits_sit_below_the_request_limit_in_hosted_mode() -> None:
    limit = config.request_timeout_seconds(HOSTED)
    call, turn = config.model_call_timeout_cap_seconds(HOSTED), config.agent_turn_budget_seconds(
        HOSTED
    )
    statement = config.statement_timeout_ms(HOSTED)
    assert (limit, call, turn, statement) == (120.0, 40.0, 60.0, 108000)
    assert turn + call < limit  # a turn that starts its last call just before the budget still ends
    assert statement / 1000 < limit


def test_the_work_limits_follow_the_requests_own_setting() -> None:
    env = _env(**{config.REQUEST_TIMEOUT_ENV: "30"})
    assert config.model_call_timeout_cap_seconds(env) == 10.0
    assert config.agent_turn_budget_seconds(env) == 15.0
    assert config.statement_timeout_ms(env) == 27000


def test_outside_hosted_mode_there_is_no_work_limit() -> None:
    for limit in (
        config.model_call_timeout_cap_seconds,
        config.agent_turn_budget_seconds,
        config.statement_timeout_ms,
    ):
        assert limit({config.REQUEST_TIMEOUT_ENV: "30"}) is None


# ---- the model client's timeout is clamped --------------------------------------------------

BASE = LLMSettings(
    base_url="https://openrouter.ai/api/v1", model="m", api_key_env="K",
    temperature=0.1, max_steps=6, timeout_s=300,
)


class Recorder:
    def __init__(self) -> None:
        self.timeouts: list[float] = []

    def __call__(self, settings, api_key=None):
        self.timeouts.append(settings.timeout_s)
        return object()


def _routers(monkeypatch: pytest.MonkeyPatch, **env: str) -> list[float]:
    monkeypatch.delenv(config.HOSTED_ENV, raising=False)
    monkeypatch.delenv(config.REQUEST_TIMEOUT_ENV, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    recorder = Recorder()
    from loan_manager.application.agent.llm_router import NoSpendMeter

    build_router(
        RouterSettings(routes=default_routes()), BASE, NoSpendMeter(), client_factory=recorder
    )
    return recorder.timeouts


def test_a_hosted_model_call_cannot_outlast_a_third_of_the_request_limit(monkeypatch) -> None:
    timeouts = _routers(monkeypatch, **{config.HOSTED_ENV: "1"})
    assert timeouts and all(t == 40.0 for t in timeouts)  # 300 s configured, clamped to R/3


def test_a_shorter_configured_model_timeout_is_kept(monkeypatch) -> None:
    monkeypatch.delenv(config.HOSTED_ENV, raising=False)
    recorder = Recorder()
    from loan_manager.application.agent.llm_router import NoSpendMeter

    monkeypatch.setenv(config.HOSTED_ENV, "1")
    short = BASE.model_copy(update={"timeout_s": 15})
    build_router(
        RouterSettings(routes=default_routes()), short, NoSpendMeter(), client_factory=recorder
    )
    assert all(t == 15 for t in recorder.timeouts)


def test_outside_hosted_mode_the_model_timeout_is_as_configured(monkeypatch) -> None:
    assert _routers(monkeypatch) and all(t == 300 for t in _routers(monkeypatch))


# ---- the agent turn stops starting steps past its budget ------------------------------------


def _rig_with_clock(budget: float | None):
    """A rig whose clock reads 30 s per model request made so far."""
    holder: dict[str, object] = {}

    def monotonic() -> float:
        llm = holder.get("llm")
        return 30.0 * len(llm.requests) if llm is not None else 0.0

    rig = make_rig(
        [_distinct_call(n) for n in range(1, 8)] + [_rec("done")],
        monotonic=monotonic,
        time_budget_s=budget,
    )
    holder["llm"] = rig.llm
    return rig


def test_a_turn_past_its_time_budget_makes_no_further_model_call() -> None:
    rig = _rig_with_clock(60.0)
    result = rig.ask("What is the date today?")
    assert result.outcome is TurnOutcome.BUDGET_EXHAUSTED
    assert len(rig.bodies) == 2  # at 0 s and 30 s; at 60 s the budget is spent


def test_a_turn_without_a_time_budget_runs_to_its_step_limit() -> None:
    rig = _rig_with_clock(None)
    result = rig.ask("What is the date today?")
    assert result.outcome is TurnOutcome.BUDGET_EXHAUSTED  # six steps, as before
    assert len(rig.bodies) == 6


def test_the_container_hands_the_hosted_budget_to_the_turn(monkeypatch) -> None:
    from loan_manager.container import Container

    from tests.unit.application.agent.test_run_agent_turn import _settings
    from tests.unit.application.agent.test_turn_graph import RecordedFakeLLM

    fake = RecordedFakeLLM([_rec("ok")], _settings())
    monkeypatch.delenv(config.HOSTED_ENV, raising=False)
    assert Container().get_run_agent_turn(fake)._graph._time_budget_s is None
    monkeypatch.setenv(config.HOSTED_ENV, "1")
    monkeypatch.delenv(config.REQUEST_TIMEOUT_ENV, raising=False)
    assert Container().get_run_agent_turn(fake)._graph._time_budget_s == 60.0
