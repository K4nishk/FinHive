"""KCH-234: a test in this suite allowed to touch the real network.
Skipped everywhere `OPENROUTER_API_KEY` is unset -- this worktree included,
per BRIEF.md ("No network calls to any LLM (no key exists here)") -- and also unless
`FINHIVE_LIVE_TESTS=1` (a key alone never makes a pytest run spend money). The call goes
through the metered router (both caps, the key's spend file), never a bare client. Marked
`llm` (pytest.ini) so a CI lane can also exclude it with `-m "not llm"`.
"""

from __future__ import annotations

import os

import pytest
from loan_manager.application.agent.llm_port import Completion

from tests.evals.conftest import live_skip_reason
from tests.evals.draft_set import build_live_run

_WHY_NOT = live_skip_reason(["llm"], os.environ)
requires_live_key = pytest.mark.skipif(_WHY_NOT is not None, reason=_WHY_NOT or "")


@pytest.mark.llm
@requires_live_key
def test_live_call_returns_completion_through_same_port() -> None:
    live = build_live_run(environ=os.environ)
    try:
        completion = live.router.complete(
            [{"role": "user", "content": "Reply with exactly the word: pong"}]
        ).completion
    finally:
        live.ledger.close()

    assert isinstance(completion, Completion)
    assert completion.model
    # `prompt_tokens` is `int | None` -- `None` when the provider's response
    # carried no usage block at all (KCH-234 review round 2, item 6) -- so a
    # bare `> 0` would raise TypeError against a live response missing usage,
    # rather than failing the assertion cleanly.
    assert completion.usage.prompt_tokens is not None and completion.usage.prompt_tokens > 0
