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

OPEN_GATE = PatternMaskingGate()  # test-only: flags raw money, nothing else


def _step(
    tool="query_securities", mode="read", args='{"status":"overdue","borrower_group":"G001"}'
):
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
    v = LayaStepJudge(StubBackend(), OPEN_GATE).judge(_step())
    assert v.mode is JudgeMode.SHADOW and v.abstained is False
    assert v.valid_probability == 0.8  # the weakest typed answer
    assert v.labels == {"tool_matches_question": 0.9, "arguments_plausible": 0.8}
    assert v.judge == "laya/abc123" and v.latency_ms >= 0


def test_propose_steps_get_the_extra_typed_question():
    backend = StubBackend()
    v = LayaStepJudge(backend, OPEN_GATE).judge(_step("extend_security", "propose"))
    assert "change_was_requested" in backend.seen[0][1] and v.valid_probability == 0.7
    read_backend = StubBackend()
    LayaStepJudge(read_backend, OPEN_GATE).judge(_step())
    assert "change_was_requested" not in read_backend.seen[0][1]


def test_the_judge_asks_about_the_tool_and_the_masked_arguments_only():
    backend = StubBackend()
    LayaStepJudge(backend, OPEN_GATE).judge(_step())
    context, questions = backend.seen[0]
    assert "query_securities" in context and "G001" in context
    assert "query_securities" in questions["tool_matches_question"]


def test_laya_abstain_flag_is_passed_through():
    v = LayaStepJudge(StubBackend(abstained=True), OPEN_GATE).judge(_step())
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
    v = LayaStepJudge(StubBackend(probs=probs), OPEN_GATE).judge(_step())
    assert v.abstained is True


def test_a_backend_failure_abstains_and_never_raises():
    judge = LayaStepJudge(StubBackend(raises=RuntimeError("rakesh sharma exploded")), OPEN_GATE)
    v = judge.judge(_step())
    assert v.abstained is True and v.valid_probability == 0.0
    assert judge.counters["abstained_on_failure"] == 1


def test_laya_missing_abstains(monkeypatch):
    monkeypatch.setitem(sys.modules, "laya", None)  # import laya -> ImportError
    with pytest.raises(LayaUnavailableError):
        load_laya_backend()
    v = LayaStepJudge(gate=OPEN_GATE).judge(_step())  # default loader
    assert v.abstained is True


def test_laya_installed_but_adapter_not_wired_abstains(monkeypatch):
    import types

    monkeypatch.setitem(sys.modules, "laya", types.ModuleType("laya"))
    assert LayaStepJudge(gate=OPEN_GATE).judge(_step()).abstained is True


def test_unmasked_prompt_never_reaches_the_backend():
    backend = StubBackend()
    gate = PatternMaskingGate(["rakesh sharma"], [250000])
    v = LayaStepJudge(backend, gate).judge(_step(args='{"borrower_name":"rakesh sharma"}'))
    assert v.abstained is True and backend.seen == []


def test_revision_is_logged_once_for_pinning_and_nothing_else(caplog):
    judge = LayaStepJudge(StubBackend(revision="deadbeef"), OPEN_GATE)
    with caplog.at_level(logging.INFO):
        judge.judge(_step())
        judge.judge(_step())
    msgs = [r.getMessage() for r in caplog.records if "revision" in r.getMessage()]
    assert len(msgs) == 1 and "deadbeef" in msgs[0]
    assert judge.observed_revision == "deadbeef"
    assert "G001" not in caplog.text and "owe" not in caplog.text


# -- fix cycle: deadline (S3) and gate rules (S4) ---------------------------------------


def test_a_slow_backend_hits_the_deadline_and_the_turn_is_not_held():
    import time

    class Slow(StubBackend):
        def classify(self, context, questions):
            time.sleep(1.0)
            return super().classify(context, questions)

    judge = LayaStepJudge(Slow(), OPEN_GATE, deadline_s=0.1)
    t0 = time.monotonic()
    v = judge.judge(_step())
    assert time.monotonic() - t0 < 0.6
    assert v.abstained is True and judge.counters["timeouts"] == 1


def test_no_gate_means_abstain_and_the_backend_never_sees_the_text():
    backend = StubBackend()
    judge = LayaStepJudge(backend)
    assert judge.judge(_step()).abstained is True
    assert backend.seen == [] and judge.counters["no_gate"] == 1


def test_a_name_past_the_clip_limit_is_still_caught():
    backend = StubBackend()
    gate = PatternMaskingGate(["zorbatron"], [])
    args = "x" * 1600 + " zorbatron"  # the name sits beyond the 1500-character clip
    v = LayaStepJudge(backend, gate).judge(_step(args=args))
    assert v.abstained is True and backend.seen == []


def test_a_name_split_by_the_clip_boundary_is_caught():
    backend = StubBackend()
    gate = PatternMaskingGate(["zorbatron"], [])
    # "Arguments: " is 11 characters, so the clip would cut the name to "zorba".
    args = "y" * (1500 - 6) + " zorbatron"
    v = LayaStepJudge(backend, gate).judge(_step(args=args))
    assert v.abstained is True and backend.seen == []


def test_obfuscated_names_in_the_prompt_are_caught_by_the_normaliser():
    backend = StubBackend()
    gate = PatternMaskingGate(["ramesh kumar"], [])
    v = LayaStepJudge(backend, gate).judge(_step(args='{"n":"Ra​mesh  Kumar"}'))
    assert v.abstained is True and backend.seen == []
