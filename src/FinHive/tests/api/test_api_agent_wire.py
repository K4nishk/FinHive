"""Ask FinHive with the real model client, over a socket to a stand-in on this computer that speaks
the provider's format: the saved key, a model that is slow, broken or failing, and the daily cap.
No request leaves the machine and every key is made up."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from finhive_app.application.agent.llm_router import RouteTier
from finhive_app.infrastructure.llm import settings as llm_settings

from tests.api.ask_scenario_support import build

SAVED_KEY = "sk-made-up-saved-on-screen-0001"
OTHER_KEY = "sk-made-up-second-key-0002"


def completion(content: str) -> bytes:
    return json.dumps({
        "id": "x", "object": "chat.completion", "created": 1, "model": "openai/gpt-6-luna",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
    }).encode()


class StandIn:
    """`plan` is what each request gets in turn: "ok", "slow", "broken", "error"; the last
    one repeats."""

    def __init__(self) -> None:
        self.plan = ["ok"]
        self.keys: list[str] = []
        self.models: list[str] = []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stand_in.keys.append(self.headers["Authorization"].removeprefix("Bearer "))
                stand_in.models.append(body["model"])
                step = stand_in.plan.pop(0) if len(stand_in.plan) > 1 else stand_in.plan[0]
                if step == "slow":
                    time.sleep(1.5)
                status, out = {
                    "broken": (200, b'{"choices": [{"mess'),
                    "error": (500, b'{"error": {"message": "stand-in failure"}}'),
                }.get(step, (200, completion("Nothing is overdue.")))
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:
                    return None  # the client gave up first

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def wire(monkeypatch):
    stand_in = StandIn()
    daily = {"cap": 50}

    def router(*_args):
        def route(name, tier, model):
            return llm_settings.RouteSettings(
                name=name, tier=tier, model=model, base_url=stand_in.url,
                api_key_env=llm_settings.DEFAULT_KEY_ENV,
            )

        return llm_settings.RouterSettings(
            daily_call_cap=daily["cap"],
            routes=(
                route("primary", RouteTier.PRIMARY, llm_settings.PRIMARY_MODEL),
                route("step-up", RouteTier.STEP_UP, llm_settings.STEP_UP_MODEL),
            ),
        )

    def base(*_args):
        return llm_settings.LLMSettings(
            base_url=stand_in.url, model=llm_settings.PRIMARY_MODEL,
            api_key_env=llm_settings.DEFAULT_KEY_ENV, max_steps=6, timeout_s=0.5,
        )

    monkeypatch.setattr(llm_settings, "load_router_settings", router)
    monkeypatch.setattr(llm_settings, "load_llm_settings", base)
    s = build(monkeypatch)
    s.stand_in, s.daily = stand_in, daily
    yield s
    s.container.shutdown()
    stand_in.server.shutdown()
    stand_in.server.server_close()


def save_key(wire, key: str = SAVED_KEY) -> None:
    got = wire.client.put("/api/security/ask-key", json={"api_key": key}, headers=wire.auth())
    assert got.status_code == 204


def set_up(wire) -> bool:
    return wire.client.get("/api/agent/status", headers=wire.auth()).json()["set_up"]


def test_a_key_saved_on_the_account_page_is_the_one_the_question_uses(wire):
    assert set_up(wire) is False
    save_key(wire)
    assert set_up(wire) is True

    got = wire.ask("What is overdue?")

    assert got.status_code == 200, got.text
    assert got.json()["answer"] == "Nothing is overdue."
    assert wire.stand_in.keys == [SAVED_KEY]


def test_a_changed_or_removed_key_takes_effect_at_the_next_question(wire):
    save_key(wire)
    wire.ask("What is overdue?")

    save_key(wire, OTHER_KEY)
    wire.ask("What is overdue?")
    assert wire.stand_in.keys == [SAVED_KEY, OTHER_KEY]

    removed = wire.client.delete("/api/security/ask-key", headers=wire.auth())
    assert removed.status_code == 204
    got = wire.ask("What is overdue?")
    assert (got.status_code, got.json()["code"]) == (503, "ask_not_set_up")
    assert set_up(wire) is False
    assert len(wire.stand_in.keys) == 2


@pytest.mark.parametrize("fault", ["slow", "broken", "error"])
def test_a_failing_first_model_is_stepped_past(wire, fault):
    save_key(wire)
    wire.stand_in.plan = [fault, "ok"]

    got = wire.ask("What is overdue?")

    assert got.json()["answer"] == "Nothing is overdue."
    assert wire.stand_in.models == ["openai/gpt-6-luna", "openai/gpt-6.1-sol"]


@pytest.mark.parametrize("fault", ["slow", "broken", "error"])
def test_when_both_models_fail_the_answer_is_a_plain_503(wire, fault):
    save_key(wire)
    wire.stand_in.plan = [fault]

    got = wire.ask("What is overdue?")

    assert (got.status_code, got.json()["code"]) == (503, "ask_unavailable")
    assert SAVED_KEY not in got.text and "stand-in failure" not in got.text


def test_the_daily_cap_stops_the_next_question_before_anything_is_sent(wire):
    wire.daily["cap"] = 1
    save_key(wire)
    assert wire.ask("What is overdue?").status_code == 200

    got = wire.ask("What is overdue?")

    assert (got.status_code, got.json()["code"]) == (429, "daily_limit_reached")
    assert len(wire.stand_in.keys) == 1
