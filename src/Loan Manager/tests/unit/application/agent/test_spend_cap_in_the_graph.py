"""#85 in the turn graph: at most 4 READ calls run in a step (LLM06), the router
is told which turn it is spending for, and the turn record carries the fallback
rate and the tool-call latency (lane I's debt, decision Q12).

Recorded fakes only: nothing here opens a socket or needs a key.
"""
from __future__ import annotations

import itertools
from decimal import Decimal
from typing import Any

from loan_manager.application.agent.graph.turn_graph import MAX_READ_CALLS_PER_STEP
from loan_manager.application.agent.llm_port import LLMTimeoutError
from loan_manager.application.agent.tool_registry import ToolRegistry
from loan_manager.application.agent.tools.observations import ok
from loan_manager.application.agent.trace import TraceKind, TurnOutcome
from loan_manager.application.use_cases.agent.run_agent_turn import RunAgentTurn

from .test_run_agent_turn import (
    OWNER,
    Spy,
    _no_propose,
    _rec,
    make_rig,
    spy_registry,
    tool_contents,
)
from .test_turn_graph import fake, router_of


def _summary_calls(count: int, first: int = 1) -> dict[str, Any]:
    """`count` distinct READ calls in one step (distinct, so none is a replay)."""
    return _rec(
        calls=[
            (f"c{n}", "get_portfolio_summary", {"limit": n})
            for n in range(first, first + count)
        ]
    )


def _read_limit_observations(rig) -> list[dict[str, Any]]:
    return [
        e.payload
        for e in rig.events
        if e.kind is TraceKind.OBSERVATION
        and (e.payload.get("error") or {}).get("code") == "READ_LIMIT"
    ]


# ── at most 4 READ calls in a step (LLM06 finding 4) ───────────────────────


def test_a_step_with_forty_read_calls_runs_four_and_refuses_the_rest() -> None:
    spy = Spy(ok(count=0))
    rig = make_rig(
        [_summary_calls(40), _rec("Done.")],
        read_registry=spy_registry("get_portfolio_summary", spy),
        propose_registry_for=_no_propose,
    )

    rig.ask("Who owes the most?")

    assert len(spy.calls) == MAX_READ_CALLS_PER_STEP == 4
    refused = _read_limit_observations(rig)
    assert len(refused) == 36
    assert all(r["error"]["failure"] == "transient" for r in refused)
    assert len(tool_contents(rig.bodies[1])) == 40  # every call is still answered


def test_the_turn_continues_after_a_full_step_and_is_not_a_validation_failure() -> None:
    """36 refusals must not use up the 2 validation retries."""
    rig = make_rig(
        [_summary_calls(40), _rec("Done.")],
        read_registry=spy_registry("get_portfolio_summary", Spy(ok(count=0))),
        propose_registry_for=_no_propose,
    )

    result = rig.ask("Who owes the most?")

    assert result.outcome is TurnOutcome.ANSWERED
    assert result.step_count == 2


def test_four_read_calls_in_a_step_all_run() -> None:
    spy = Spy(ok(count=0))
    rig = make_rig(
        [_summary_calls(4), _rec("Done.")],
        read_registry=spy_registry("get_portfolio_summary", spy),
        propose_registry_for=_no_propose,
    )

    rig.ask("Who owes the most?")

    assert len(spy.calls) == 4 and _read_limit_observations(rig) == []


def test_a_refused_read_runs_when_the_model_asks_again_in_the_next_step() -> None:
    spy = Spy(ok(count=0))
    rig = make_rig(
        [_summary_calls(5), _summary_calls(1, first=5), _rec("Done.")],
        read_registry=spy_registry("get_portfolio_summary", spy),
        propose_registry_for=_no_propose,
    )

    result = rig.ask("Who owes the most?")

    assert result.outcome is TurnOutcome.ANSWERED
    assert [c.limit for c in spy.calls] == [1, 2, 3, 4, 5]  # the fifth ran in step 2
    assert len(_read_limit_observations(rig)) == 1


def test_the_step_budget_still_ends_a_turn_that_keeps_asking_for_more() -> None:
    """The cap does not lift MAX_STEPS: six full steps still end the turn."""
    rig = make_rig(
        [_summary_calls(6, first=n * 6 + 1) for n in range(6)],
        read_registry=spy_registry("get_portfolio_summary", Spy(ok(count=0))),
        propose_registry_for=_no_propose,
    )

    result = rig.ask("Who owes the most?")

    assert result.outcome is TurnOutcome.BUDGET_EXHAUSTED
    assert result.step_count == 6


# ── the router is told which turn it spends for ────────────────────────────


class TurnLedger:
    """A spend ledger that notes the turn id of every reservation."""

    def __init__(self) -> None:
        self.reserved_for: list[str] = []
        self.ended: list[str] = []

    def month_to_date_usd(self) -> Decimal:
        return Decimal(0)

    recorded_usd = month_to_date_usd

    def reserve(self, turn_id: str, estimate: Decimal, cap: Decimal, daily_cap=None) -> str:
        self.reserved_for.append(turn_id)
        return f"r{len(self.reserved_for)}"

    def settle(self, reservation_id: str, actual: Decimal) -> None:
        return None

    def end_turn(self, turn_id: str) -> None:
        self.ended.append(turn_id)


def test_the_ledger_is_filed_under_the_id_the_turn_is_recorded_under() -> None:
    """So the recorded turn and its ledger rows are one entry, never two."""
    ledger = TurnLedger()
    rig = make_rig(
        llm=router_of(fake("luna", [_rec("Done.")]), fake("sol", []), meter=ledger)
    )

    rig.ask("What is the date today?")

    assert rig.recorder.records[0].turn_id == "turn-1"
    assert ledger.reserved_for == ["turn-1"]
    assert ledger.ended == ["turn-1"]  # told once the turn is recorded


def test_a_ledger_that_fails_to_tidy_up_never_fails_the_answer() -> None:
    class Broken(TurnLedger):
        def end_turn(self, turn_id: str) -> None:
            raise RuntimeError("Anil Kumar 150000")

    rig = make_rig(
        llm=router_of(fake("luna", [_rec("Done.")]), fake("sol", []), meter=Broken())
    )

    result = rig.ask("What is the date today?")

    assert result.outcome is TurnOutcome.ANSWERED


# ── lane I's debt: the fallback rate and the tool-call latency ─────────────


class _Down:
    def complete(self, messages, tools=None):
        raise LLMTimeoutError("Anil Kumar owes 5,50,000")


def test_the_turn_record_marks_each_call_that_fell_back_to_another_route() -> None:
    rig = make_rig(llm=router_of(_Down(), fake("sol", [_rec("Done.")])))  # type: ignore[arg-type]

    rig.ask("What is the date today?")

    record = rig.recorder.records[0]
    assert record.fell_back == (True,)
    assert record.fallback_calls == 1 and record.fallback_rate == Decimal(1)


def test_a_turn_with_no_fallback_has_a_zero_fallback_rate() -> None:
    rig = make_rig(llm=router_of(fake("luna", [_rec("Done.")]), fake("sol", [])))

    rig.ask("What is the date today?")

    record = rig.recorder.records[0]
    assert record.fell_back == (False,)
    assert record.fallback_rate == Decimal(0)


def test_the_fallback_rate_is_the_share_of_calls_across_a_whole_turn() -> None:
    from .test_run_agent_turn import _ctx_call

    class FlakyOnce:
        def __init__(self) -> None:
            self.sent = 0
            self.inner = fake("luna", [_ctx_call(1), _rec("Done.")])

        def complete(self, messages, tools=None):
            self.sent += 1
            if self.sent == 2:
                raise LLMTimeoutError("slow")  # the second call falls back to sol
            return self.inner.complete(messages, tools)

    rig = make_rig(llm=router_of(FlakyOnce(), fake("sol", [_rec("Done.")])))  # type: ignore[arg-type]

    rig.ask("What is the date today?")

    record = rig.recorder.records[0]
    assert record.fell_back == (False, True)
    assert record.fallback_rate == Decimal("0.5")


def test_the_turn_record_times_every_tool_handler_that_ran() -> None:
    ticks = itertools.count()
    spy = Spy(ok(count=0))
    rig = make_rig(
        [_summary_calls(2), _rec("Done.")],
        read_registry=spy_registry("get_portfolio_summary", spy),
        propose_registry_for=_no_propose,
    )
    uc = RunAgentTurn(
        rig.llm, rig.uc._read_registry, _no_propose, recorder=rig.recorder,
        monotonic=lambda: next(ticks) * 0.01,  # every reading is 10 ms after the last
    )

    uc.execute(rig.conv, "Who owes the most?", OWNER)

    timings = rig.recorder.records[0].tool_timings
    assert [(t.tool, round(t.latency_ms)) for t in timings] == [
        ("get_portfolio_summary", 10),
        ("get_portfolio_summary", 10),
    ]
    assert round(rig.recorder.records[0].tool_latency_ms) == 20


def test_a_refused_call_is_not_timed_as_a_tool_run() -> None:
    rig = make_rig(
        [_summary_calls(6), _rec("Done.")],
        read_registry=ToolRegistry({"get_portfolio_summary": Spy(ok(count=0))}),
        propose_registry_for=_no_propose,
    )

    rig.ask("Who owes the most?")

    assert len(rig.recorder.records[0].tool_timings) == 4  # two were refused, never run


# ── a real turn through the real router, ledger and recorder ───────────────


def test_a_real_turn_is_one_entry_across_its_ledger_rows_and_its_recorded_row(
    tmp_path,
) -> None:
    """The router reserves under the turn's id, the recorder writes the turn under
    the same id, and the month counts the call once, at its real cost."""
    from loan_manager.application.agent.llm_router import ModelRoute, RouteTier, RoutingLLM
    from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
    from loan_manager.infrastructure.database.models import Base, SpendBase, SpendLedgerModel
    from loan_manager.infrastructure.database.session import configure_sqlite_transactions
    from loan_manager.infrastructure.llm.fake import RecordedFakeLLM
    from loan_manager.infrastructure.llm.router_factory import PriceTableEstimator
    from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import (
        SqlAlchemySpendMeter,
    )
    from loan_manager.infrastructure.repositories.sqlalchemy_turn_recorder import (
        SqlAlchemyTurnRecorder,
    )
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from .test_run_agent_turn import _settings

    engine = configure_sqlite_transactions(create_engine(f"sqlite:///{tmp_path / 'turn.db'}"))
    Base.metadata.create_all(engine)
    upgrade_to_head(engine)  # 0007 drops the ledger's own spend table, so make it after
    SpendBase.metadata.create_all(engine)  # the spend file's table (Q38)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    meter = SqlAlchemySpendMeter(factory)
    port = RecordedFakeLLM([{**_rec("Done."), "model": "openai/gpt-6-luna"}], _settings())
    router = RoutingLLM(
        [ModelRoute("luna", RouteTier.PRIMARY, "openai/gpt-6-luna", port)],
        cost_estimator=PriceTableEstimator(),
        meter=meter,
    )
    rig = make_rig(llm=router)
    uc = RunAgentTurn(
        router, ToolRegistry({}), _no_propose,
        recorder=SqlAlchemyTurnRecorder(factory), new_id=lambda: "turn-xyz",
    )

    result = uc.execute(rig.conv, "What is the date today?", OWNER)

    assert result.outcome is TurnOutcome.ANSWERED
    with factory() as session:
        rows = list(session.execute(select(SpendLedgerModel)).scalars())
    assert [r.turn_id for r in rows] == ["turn-xyz"]
    assert rows[0].settled_usd == "0.000015"  # 100 prompt at 0.10 + 10 completion at 0.50 per Mtok
    assert meter.month_to_date_usd() == Decimal("0.000015")  # once, not 0.000030
    engine.dispose()


def test_the_fallback_rate_is_unknown_not_zero_when_a_turn_did_not_record_it() -> None:
    from loan_manager.application.agent.llm_port import Completion, Usage
    from loan_manager.application.interfaces.turn_recorder import TurnRecord

    completion = Completion("a", (), "stop", "m", Usage(1, 1, 1.0, Decimal(0), None))
    base = dict(
        conversation_id="c", turn_id="t", prompt_version="pv", user_text="q",
        outcome=TurnOutcome.ANSWERED, step_count=1, events=(),
    )

    assert TurnRecord(**base, completions=(completion,)).fallback_rate is None  # not recorded
    assert TurnRecord(**base, completions=()).fallback_rate is None  # no call to rate
    assert TurnRecord(**base, completions=(completion,), fell_back=(True,)).fallback_rate == 1
