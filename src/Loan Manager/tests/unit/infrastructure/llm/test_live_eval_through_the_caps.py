"""Q22: a live eval sends through the app's metered router, and the daily cap stops it,
with the REAL `OpenAICompatClient` over an `httpx.MockTransport`: real request building,
real response parsing, zero sockets, no key. The offline eval lane blocks the OpenAI
client, so this test lives with the client's other transport tests.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
from loan_manager.application.agent.llm_router import DEFAULT_DAILY_CALL_CAP
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.llm.openai_compat_client import OpenAICompatClient
from loan_manager.infrastructure.repositories.sqlalchemy_spend_meter import SqlAlchemySpendMeter
from sqlalchemy.orm import sessionmaker

from tests.evals import draft_set as ds

CASES = ["g-ctx-01", "g-ctx-02", "g-ctx-03", "g-res-01", "g-res-02", "g-res-03"]


def _body() -> dict:
    return {
        "id": "chatcmpl-test", "object": "chat.completion", "created": 0,
        "model": "openai/gpt-6-luna",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "I don't have that.", "tool_calls": None},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.0001},
    }


def test_a_live_eval_stops_at_the_daily_cap_and_the_wire_sees_exactly_the_cap(
    tmp_path: Path, capsys
) -> None:
    wire: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        wire.append(request)
        return httpx.Response(200, json=_body())

    def factory(settings, api_key=None):
        return OpenAICompatClient(
            settings,
            api_key=api_key or "test-key",
            _http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"llm": {
        "base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-6-luna",
        "api_key_env": "OPENROUTER_API_KEY", "max_steps": 6, "timeout_s": 60,
        "daily_call_cap": 4,
    }}))
    db = tmp_path / "ledger.db"
    engine = create_sqlite_engine(db)
    Base.metadata.create_all(engine)

    code = ds.main(
        ["--live", "--ids", *CASES, "--settings", str(settings), "--ledger", str(db)],
        environ={ds.LIVE_KEY_ENV: "not-a-real-key"},
        client_factory=factory,
    )

    assert code == ds.EXIT_STOPPED_AT_CAP
    assert len(wire) == 4  # four requests on the wire, and the fifth was never made
    meter = SqlAlchemySpendMeter(sessionmaker(bind=engine, expire_on_commit=False))
    assert meter.calls_today() == 4
    assert "stopped at the daily cap after 4 of 6" in capsys.readouterr().err
    assert DEFAULT_DAILY_CALL_CAP == 50  # and with no setting, the cap is the owner's 50
