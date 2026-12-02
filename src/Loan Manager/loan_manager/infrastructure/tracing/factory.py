"""Build the tracer from settings, and make sure it is flushed on exit.

Order matters (course lesson, LLM tracing): call `build_tracer` and
`install_tracing` BEFORE any model client is created, or early calls go
untraced. `install_tracing` registers one atexit flush, and returns the tracer
so the desktop app can also call `tracer.flush()` from `aboutToQuit`.
"""

from __future__ import annotations

import atexit
import logging
import os
from collections.abc import Mapping
from typing import Any

from loan_manager.application.agent.llm_router import MaskingGate
from loan_manager.application.interfaces.tracing import TurnTracer
from loan_manager.infrastructure.tracing.arize import (
    ARIZE_API_KEY_ENV,
    ARIZE_SPACE_ID_ENV,
    ArizeTurnTracer,
    clean_credential,
)
from loan_manager.infrastructure.tracing.noop import NoopTurnTracer

logger = logging.getLogger(__name__)

EXPORTER_ARIZE = "arize"


def build_tracer(
    settings: Mapping[str, Any],
    gate: MaskingGate,
    environ: Mapping[str, str] | None = None,
    *,
    exporter: Any = None,
) -> TurnTracer:
    """Noop unless `settings["tracing"]["exporter"] == "arize"`. Missing
    credentials or a missing OpenTelemetry install fall back to Noop (tracing
    off), never an error: a trace must not stop the app starting."""
    environ = os.environ if environ is None else environ
    block = settings.get("tracing") if isinstance(settings, Mapping) else None
    choice = block.get("exporter") if isinstance(block, Mapping) else None
    if choice != EXPORTER_ARIZE:
        return NoopTurnTracer()
    key = clean_credential(environ.get(ARIZE_API_KEY_ENV))
    space = clean_credential(environ.get(ARIZE_SPACE_ID_ENV))
    if exporter is None and not (key and space):
        logger.warning("tracing is off: Arize credentials are missing or malformed")
        return NoopTurnTracer()
    try:
        return ArizeTurnTracer(gate, api_key=key, space_id=space, exporter=exporter)
    except Exception as exc:  # noqa: BLE001 - tracing must not stop the app starting
        logger.warning(
            "tracing is off: the Arize exporter failed to build (%s)", type(exc).__name__
        )
        return NoopTurnTracer()


_registered: list[Any] = []


def install_tracing(tracer: Any) -> Any:
    """Register the exit flush for `tracer` (once per tracer)."""
    if any(t is tracer for t in _registered):
        return tracer
    _registered.append(tracer)

    def _flush_and_close() -> None:
        try:
            tracer.flush()
            tracer.shutdown()
        except Exception:  # noqa: BLE001 - exit must not fail on a trace
            return None

    atexit.register(_flush_and_close)
    return tracer
