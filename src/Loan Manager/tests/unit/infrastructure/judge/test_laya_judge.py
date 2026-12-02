"""The Laya judge, against a stub. Laya itself is never imported here."""

from __future__ import annotations

import logging
import sys

import pytest
from loan_manager.application.agent.graph.contract import JudgeMode, ProposedStep
from loan_manager.infrastructure.judge import (
    LayaAnswer,
    LayaStepJudge,
    LayaUnavailableError,
    load_laya_backend,
)
from loan_manager.infrastructure.tracing import PatternMaskingGate


def _step(tool="query_loans", mode="read", args='{"status":"overdue","borrower_group":"G001"}'):
    return ProposedStep(
        "t1",
        2,
        tool,
        mode,
        args,
        "how much does G001 owe?",
        ("{'count': 2, 'total_amount': 'AMOUNT_1'}",),
    )


class StubBackend:
    def __init__(self, probs=None, abstained=False, revision="abc123", raises=None):
        self.probs = (
            {"tool_matches_question": 0.9, "arguments_plausible": 0.8, "change_was_requested": 0.7}
            if probs is None
            else probs
        )
        self.abstained, self.revision, self.raises = abstained, revision, raises
        self.seen: list[tuple[str, dict]] = []

    def classify(self, context, questions):
        self.seen.append((context, dict(questions)))
        if self.raises:
            raise self.raises
        return LayaAnswer(self.probs, self.abstained, self.revision)


def test_verdict_carries_calibrated_probability_labels_and_shadow_mode():
    v = LayaStepJudge(StubBackend()).judge(_step())
    assert v.mode is JudgeMode.SHADOW and v.abstained is False
    assert v.valid_probability == 0.8  # the weakest typed answer
    assert v.labels == {"tool_matches_question": 0.9, "arguments_plausible": 0.8}
    assert v.judge == "laya/abc123" and v.latency_ms >= 0


def test_propose_steps_get_the_extra_typed_question():
    backend = StubBackend()
    v = LayaStepJudge(backend).judge(_step("extend_loan", "propose"))
    assert "change_was_requested" in backend.seen[0][1] and v.valid_probability == 0.7
    read_backend = StubBackend()
    LayaStepJudge(read_backend).judge(_step())
    assert "change_was_requested" not in read_backend.seen[0][1]


def test_the_judge_asks_about_the_tool_and_the_masked_arguments_only():
    backend = StubBackend()
    LayaStepJudge(backend).judge(_step())
    context, questions = backend.seen[0]
    assert "query_loans" in context and "G001" in context
    assert "query_loans" in questions["tool_matches_question"]


def test_laya_abstain_flag_is_passed_through():
    v = LayaStepJudge(StubBackend(abstained=True)).judge(_step())
    assert v.abstained is True and v.mode is JudgeMode.SHADOW


@pytest.mark.parametrize(
    "probs",
    [
        {},
        {"tool_matches_question": 0.9},
        {"tool_matches_question": 1.4, "arguments_plausible": 0.5},
        {"tool_matches_question": "yes", "arguments_plausible": 0.5},
        {"tool_matches_question": True, "arguments_plausible": 0.5},
    ],
)
def test_malformed_answers_abstain(probs):
    v = LayaStepJudge(StubBackend(probs=probs)).judge(_step())
    assert v.abstained is True


def test_a_backend_failure_abstains_and_never_raises():
    judge = LayaStepJudge(StubBackend(raises=RuntimeError("rakesh sharma exploded")))
    v = judge.judge(_step())
    assert v.abstained is True and v.valid_probability == 0.0
    assert judge.counters["abstained_on_failure"] == 1


def test_laya_missing_abstains(monkeypatch):
    monkeypatch.setitem(sys.modules, "laya", None)  # import laya -> ImportError
    with pytest.raises(LayaUnavailableError):
        load_laya_backend()
    v = LayaStepJudge().judge(_step())  # default loader
    assert v.abstained is True


def test_laya_installed_but_adapter_not_wired_abstains(monkeypatch):
    import types

    monkeypatch.setitem(sys.modules, "laya", types.ModuleType("laya"))
    assert LayaStepJudge().judge(_step()).abstained is True


def test_unmasked_prompt_never_reaches_the_backend():
    backend = StubBackend()
    gate = PatternMaskingGate(["rakesh sharma"], [250000])
    v = LayaStepJudge(backend, gate).judge(_step(args='{"borrower_name":"rakesh sharma"}'))
    assert v.abstained is True and backend.seen == []


def test_revision_is_logged_once_for_pinning_and_nothing_else(caplog):
    judge = LayaStepJudge(StubBackend(revision="deadbeef"))
    with caplog.at_level(logging.INFO):
        judge.judge(_step())
        judge.judge(_step())
    msgs = [r.getMessage() for r in caplog.records if "revision" in r.getMessage()]
    assert len(msgs) == 1 and "deadbeef" in msgs[0]
    assert judge.observed_revision == "deadbeef"
    assert "G001" not in caplog.text and "owe" not in caplog.text
