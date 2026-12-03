"""Record a live cassette for an eval case -- OWNER-ONLY (KCH-248).

    OPENROUTER_API_KEY=... python -m tests.evals.record smoke-001 [smoke-002 ...]

Runs the case against the live model once and writes `cassettes/<id>.json`
with `meta.source = "recorded"`. Refuses (exit 2, before any client is built)
when `CI` is set or `OPENROUTER_API_KEY` is not: cloud agents and pipelines
never record (ARB U-3); a recording spends money and is reviewed like code.

The request goes through the metered router (`draft_set.build_live_run`): both caps count in
the key's spend file, together with the app. It stops (exit 3, that case is not written) at a
cap, and (exit 2) when the spend file cannot be used.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from loan_manager.application.agent.system_prompt import PROMPT_VERSION

from tests.evals.conftest import LIVE_KEY_ENV
from tests.evals.draft_set import CAP_OUTCOMES, EXIT_STOPPED_AT_CAP, build_live_run
from tests.evals.fixture import use_ephemeral_key_ring
from tests.evals.harness import LiveCapture, cassette_path, completion_to_dict, run_case
from tests.evals.schema import load_cases


def refusal_reason(environ: Mapping[str, str]) -> str | None:
    if environ.get("CI"):
        return "refusing to record: CI is set. Cassettes are recorded by the owner, locally."
    if not environ.get(LIVE_KEY_ENV):
        return f"refusing to record: {LIVE_KEY_ENV} is not set."
    return None


def main(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    client_factory: Callable[..., Any] | None = None,
    settings_path: Path | None = None,
    now: Callable[[], Any] | None = None,
) -> int:
    environ = os.environ if environ is None else environ
    reason = refusal_reason(environ)
    if reason:
        sys.stderr.write(reason + "\n")
        return 2

    parser = argparse.ArgumentParser(prog="python -m tests.evals.record")
    parser.add_argument("case_ids", nargs="+")
    args = parser.parse_args(argv)
    cases = {c.id: c for c in load_cases()}
    unknown = [i for i in args.case_ids if i not in cases]
    if unknown:
        sys.stderr.write(f"unknown case id(s): {', '.join(unknown)}\n")
        return 2

    from loan_manager.application.agent.llm_port import LLMConfigError

    use_ephemeral_key_ring()
    capture = LiveCapture()
    try:
        live = build_live_run(
            settings_path=settings_path, environ=environ, client_factory=client_factory,
            now=now, wrap_client=capture.wrap,
        )
    except LLMConfigError as exc:
        sys.stderr.write(f"refusing to record: {exc}\n")
        return 2
    try:
        return _record(args.case_ids, cases, live, capture)
    finally:
        live.ledger.close()


def _record(case_ids: list[str], cases: Mapping[str, Any], live: Any, capture: Any) -> int:
    for case_id in case_ids:
        refused_before = live.ledger.unavailable_count
        capture.requests.clear()
        capture.completions.clear()
        run = run_case(cases[case_id], live.router, capture=capture)
        if live.ledger.unavailable_count > refused_before:
            sys.stderr.write(f"stopped: the spend file could not be used; {case_id} not recorded\n")
            return 2
        if run.result.outcome.value in CAP_OUTCOMES:
            sys.stderr.write(
                f"stopped at a spending cap ({run.result.outcome.value}); {case_id} not recorded\n"
            )
            return EXIT_STOPPED_AT_CAP
        payload = {
            "meta": {
                "source": "recorded",
                "prompt_version": PROMPT_VERSION,
                "model": run.completions[0].model if run.completions else "unknown",
                "recorded_on": date.today().isoformat(),
            },
            "completions": [completion_to_dict(c) for c in run.completions],
        }
        cassette_path(case_id).write_text(json.dumps(payload, indent=2) + "\n")
        sys.stdout.write(f"recorded {case_id}: {run.result.outcome.value}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
