"""A StepJudge that asks Laya typed questions about one proposed tool step.

Shadow mode only: the verdict is recorded and never changes the turn. The
judge sees masked text only (the `ProposedStep` fields are tokenised), and
checks its own prompt with the masking gate before anything reaches the model.

ASI08: a judge failure never blocks a turn. When `laya` is not installed, the
backend raises, the gate rejects the prompt or anything else goes wrong,
`judge()` returns an abstained verdict and never raises.

Pinning (principle 5): nothing about Laya is pinned yet. The backend reports
the model revision it loaded; the judge logs it once (the revision only) so
the owner can pin it when Laya is installed. `observed_revision` holds it.

[UNVERIFIED] The real `laya` API was not available in the build lane, so
`load_laya_backend` does not guess its calls: it imports `laya` and, until the
adapter is wired against the installed package, raises `LayaUnavailableError`.
The judge then abstains on every step, which is the safe state.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from loan_manager.application.agent.graph.contract import (
    JudgeMode,
    ProposedStep,
    StepVerdict,
)
from loan_manager.application.agent.llm_router import MaskingGate

logger = logging.getLogger(__name__)

# The typed questions. Each is answered yes/no with a calibrated probability.
JUDGE_QUESTIONS: Mapping[str, str] = {
    "tool_matches_question": "Does calling the tool '{tool}' fit what the person asked?",
    "arguments_plausible": "Are the tool arguments plausible for what the person asked?",
}
PROPOSE_QUESTIONS: Mapping[str, str] = {
    "change_was_requested": "Did the person ask for a change to a loan, not only a question?",
}
_MAX_OBSERVATIONS = 3
_MAX_FIELD_CHARS = 1500


class LayaUnavailableError(Exception):
    """Laya is not installed, or its adapter is not wired yet."""


@dataclass(frozen=True)
class LayaAnswer:
    probabilities: Mapping[str, float]  # question key -> calibrated P(yes)
    abstained: bool
    revision: str | None = None  # the model revision actually loaded
    extra: dict[str, Any] = field(default_factory=dict)


class LayaBackend(Protocol):
    def classify(self, context: str, questions: Mapping[str, str]) -> LayaAnswer: ...


def load_laya_backend() -> LayaBackend:
    """Import `laya` lazily. Raises `LayaUnavailableError` when it is missing
    or the adapter is not wired."""
    try:
        import laya  # noqa: F401  (lazy on purpose)
    except ImportError as exc:
        raise LayaUnavailableError("laya is not installed") from exc
    raise LayaUnavailableError("laya adapter not wired to the installed package yet")


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_FIELD_CHARS else text[:_MAX_FIELD_CHARS]


def build_context(step: ProposedStep) -> str:
    lines = [
        f"Question: {_clip(step.question_tokenised)}",
        f"Proposed tool: {step.tool} (mode: {step.tool_mode})",
        f"Arguments: {_clip(step.arguments_tokenised)}",
    ]
    for obs in step.prior_observations_tokenised[-_MAX_OBSERVATIONS:]:
        lines.append(f"Earlier result: {_clip(obs)}")
    return "\n".join(lines)


class LayaStepJudge:
    def __init__(
        self,
        backend: LayaBackend | None = None,
        gate: MaskingGate | None = None,
        *,
        loader: Any = load_laya_backend,
        clock: Any = time.monotonic,
    ) -> None:
        self._backend = backend
        self._loader = loader
        self._gate = gate
        self._clock = clock
        self.observed_revision: str | None = None
        self.counters: dict[str, int] = {"judged": 0, "abstained_on_failure": 0}

    # -- StepJudge -----------------------------------------------------------
    def judge(self, step: ProposedStep) -> StepVerdict:
        started = self._clock()
        try:
            return self._judge(step, started)
        except Exception:  # noqa: BLE001 - ASI08: never raise, never log the text
            return self._abstain(started, "error")

    def _judge(self, step: ProposedStep, started: float) -> StepVerdict:
        backend = self._backend_or_load()
        context = build_context(step)
        if self._gate is not None:
            self._gate.check([{"role": "user", "content": context}])
        questions = {key: text.format(tool=step.tool) for key, text in JUDGE_QUESTIONS.items()}
        if step.tool_mode == "propose":
            questions.update(PROPOSE_QUESTIONS)
        answer = backend.classify(context, questions)
        self._note_revision(answer.revision)
        labels = self._labels(answer, questions)
        if answer.abstained or labels is None:
            return self._abstain(started, "abstained", labels or {})
        self.counters["judged"] += 1
        return StepVerdict(
            valid_probability=min(labels.values()),
            abstained=False,
            mode=JudgeMode.SHADOW,
            judge=self._name(),
            latency_ms=self._ms(started),
            labels=labels,
        )

    # -- helpers -------------------------------------------------------------
    def _backend_or_load(self) -> LayaBackend:
        if self._backend is None:
            self._backend = self._loader()
        return self._backend

    @staticmethod
    def _labels(answer: LayaAnswer, questions: Mapping[str, str]) -> dict[str, float] | None:
        out: dict[str, float] = {}
        for key in questions:
            value = answer.probabilities.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return None
            if not 0.0 <= float(value) <= 1.0:
                return None
            out[key] = float(value)
        return out

    def _note_revision(self, revision: str | None) -> None:
        if revision and revision != self.observed_revision:
            self.observed_revision = revision
            logger.info("laya model revision observed (pin this): %s", revision)

    def _name(self) -> str:
        return f"laya/{self.observed_revision or 'unpinned'}"

    def _ms(self, started: float) -> float:
        return max((self._clock() - started) * 1000.0, 0.0)

    def _abstain(
        self, started: float, reason: str, labels: Mapping[str, float] | None = None
    ) -> StepVerdict:
        if reason != "abstained":
            self.counters["abstained_on_failure"] += 1
        return StepVerdict(
            valid_probability=0.0,
            abstained=True,
            mode=JudgeMode.SHADOW,
            judge=self._name(),
            latency_ms=self._ms(started),
            labels=dict(labels or {}),
        )
