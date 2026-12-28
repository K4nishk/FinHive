"""Shared stand-ins for the Ask FinHive scenario tests. The book is the demo ledger (made-up names
only), the app is the real one, and only the model is scripted: no test makes a live model call."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.api.ask_service import AskService
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.container import Container
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.llm.fake import RecordedFakeLLM
from finhive_app.infrastructure.llm.settings import LLMSettings
from finhive_app.infrastructure.seed.demo_seed import seed_demo_book

TODAY = date(2026, 12, 28)
URL = "/api/agent/turns"
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}

SETTINGS = LLMSettings(
    base_url="https://openrouter.ai/api/v1", model="recorded/ask-scenarios",
    api_key_env="OPENROUTER_API_KEY", temperature=0.1, max_steps=6, timeout_s=60,
)


def reply(content: str | None = None, *calls: tuple[str, Any]) -> dict:
    """One model reply: text, or tool calls as (name, arguments). Arguments given as a string are
    sent exactly as written (broken JSON)."""
    tool_calls = [
        {"id": f"c{i}-{secrets.token_hex(3)}", "name": name,
         "arguments": args if isinstance(args, str) else json.dumps(args)}
        for i, (name, args) in enumerate(calls)
    ]
    return {
        "content": content, "tool_calls": tool_calls,
        "finish_reason": "tool_calls" if tool_calls else "stop", "model": "recorded/ask-scenarios",
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "latency_ms": 1.0},
    }


class Script(RecordedFakeLLM):
    """A scripted model whose step may also be a function of what it was sent, so that it can
    answer with the tokens a tool result holds, as a real model would."""

    def __init__(self, *steps: dict | Callable[[list[dict]], dict]) -> None:
        super().__init__(list(steps), SETTINGS)

    def _to_completion(self, recording: Any) -> Any:
        if callable(recording):
            recording = recording(self.requests[-1]["messages"])
        return super()._to_completion(recording)

    def sent(self) -> str:
        """Every message and tool this model was ever sent, without the system prompt."""
        return json.dumps(
            [[m for m in r["messages"] if m["role"] != "system"] for r in self.requests],
            ensure_ascii=False,
        )


def results(messages: list[dict]) -> list[dict]:
    """The tool results in a request, parsed."""
    return [
        json.loads(m["content"].split("\n", 1)[1].rsplit("\n", 1)[0])
        for m in messages
        if m["role"] == "tool"
    ]


def question(messages: list[dict]) -> str:
    """The typed question as the model sees it (names and amounts as tokens)."""
    return next(m["content"] for m in messages if m["role"] == "user")


def build(monkeypatch, *, seeded: bool = True) -> SimpleNamespace:
    monkeypatch.delenv(config.HOSTED_ENV, raising=False)
    monkeypatch.delenv(config.ASK_ENABLED_ENV, raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.get_key_ring()  # as at a real start: its own key, made before anything is stored
    container.clock = FixedClock(TODAY)
    provider = container.identity_provider()
    passwords, user_ids = {}, {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        user_ids[role] = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(user_ids[role], "org-1", "Test Org", role, True))
    if seeded:
        seed_demo_book(DatabaseSession.get_session, today=TODAY)
    app = create_app(container, extra_routers=service_routers())
    s = SimpleNamespace(container=container, app=app, user_ids=user_ids)
    s.client = TestClient(app, raise_server_exceptions=False)
    tokens: dict[Role, str] = {}

    def auth(role: Role = Role.OWNER) -> dict[str, str]:
        if role not in tokens:
            tokens[role] = provider.sign_in(EMAILS[role], passwords[role]).access_token
        return {"Authorization": f"Bearer {tokens[role]}"}

    def use(llm: Any) -> Any:
        app.state.ask_service = AskService(container, llm=llm)
        return llm

    def ask(text: str, role: Role = Role.OWNER) -> Any:
        return s.client.post(URL, json={"question": text}, headers=auth(role))

    def rows(path: str) -> list[dict]:
        out: list[dict] = []
        page = 1
        while True:
            got = s.client.get(path, params={"page": page, "page_size": 100}, headers=auth())
            body = got.json()
            out.extend(body["items"])
            if not body["items"] or len(out) >= body["total"]:
                return out
            page += 1

    s.auth, s.use, s.ask, s.rows = auth, use, ask, rows
    return s
