"""Wave 3, lane W-F (Q40, KCH-191): AF4, `POST /api/agent/turns/{turn_id}/feedback`.

Real app, real Container on a throwaway ledger, real sign-in. Turns are recorded through the
real turn recorder, so `asked_by` is what production writes. The note is fake NPI
(`zorbaxquill`) that must never appear in an error body, a log line or the ledger file in clear.
"""

from __future__ import annotations

import logging
import secrets
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.agent.trace import TraceEvent, TraceKind, TurnOutcome
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.interfaces.turn_recorder import TurnRecord
from loan_manager.container import Container
from loan_manager.infrastructure.database.models import AgentTurnModel
from loan_manager.infrastructure.database.session import DatabaseSession

NOTE = "zorbaxquill is missing, 7654321 too"
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
URL = "/api/agent/turns/{}/feedback"


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    passwords, user_ids = {}, {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        user_ids[role] = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(user_ids[role], "org-1", "Test Org", role, True))

    s = SimpleNamespace(container=container, user_ids=user_ids)
    s.client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }

    def turn(
        turn_id: str, role: Role | None, outcome: TurnOutcome = TurnOutcome.ANSWERED
    ) -> str:
        """Record a turn that `role` asked (None: a turn with no known asker); by default an
        answered one."""
        final = TraceEvent(TraceKind.FINAL, 1, 6, text="an answer", outcome=outcome)
        container.turn_recorder.record(
            TurnRecord(
                conversation_id="c", turn_id=turn_id, prompt_version="pv", user_text="a question",
                outcome=outcome, step_count=1, events=(final,), completions=(),
                latency_ms=1, asked_by=user_ids[role] if role else None,
            )
        )
        return turn_id

    def stored(turn_id: str) -> tuple:
        with DatabaseSession.get_session() as session:
            row = session.get(AgentTurnModel, turn_id)
            return row.feedback, row.feedback_note

    s.turn, s.stored = turn, stored
    yield s
    container.shutdown()


@pytest.mark.parametrize("role", list(Role))
def test_every_role_rates_its_own_turn_and_gets_204_with_no_body(stack, role):
    turn_id = stack.turn("t-own", role)

    response = stack.client.post(
        URL.format(turn_id), json={"rating": "down", "note": NOTE}, headers=stack.auth(role)
    )

    assert response.status_code == 204
    assert response.content == b""
    assert stack.stored(turn_id) == ("down", NOTE)


def test_rating_again_changes_the_rating_and_a_thumbs_up_drops_the_note(stack):
    turn_id = stack.turn("t-again", Role.VIEWER)
    post = lambda body: stack.client.post(  # noqa: E731
        URL.format(turn_id), json=body, headers=stack.auth(Role.VIEWER)
    )

    assert post({"rating": "down", "note": NOTE}).status_code == 204
    assert post({"rating": "up"}).status_code == 204

    assert stack.stored(turn_id) == ("up", None)


def test_another_users_turn_is_404_and_looks_exactly_like_a_turn_that_does_not_exist(stack):
    stack.turn("t-owners", Role.OWNER)

    theirs = stack.client.post(
        URL.format("t-owners"), json={"rating": "up"}, headers=stack.auth(Role.VIEWER)
    )
    missing = stack.client.post(
        URL.format("t-missing"), json={"rating": "up"}, headers=stack.auth(Role.VIEWER)
    )

    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert theirs.headers["content-type"].startswith("application/problem+json")
    assert stack.stored("t-owners") == (None, None)


def test_even_an_owner_cannot_rate_a_turn_someone_else_asked(stack):
    stack.turn("t-viewers", Role.VIEWER)

    response = stack.client.post(
        URL.format("t-viewers"), json={"rating": "down"}, headers=stack.auth(Role.OWNER)
    )

    assert response.status_code == 404
    assert stack.stored("t-viewers") == (None, None)


def test_a_turn_with_no_recorded_asker_is_404_for_everyone(stack):
    stack.turn("t-legacy", None)

    for role in Role:
        response = stack.client.post(
            URL.format("t-legacy"), json={"rating": "up"}, headers=stack.auth(role)
        )
        assert response.status_code == 404
    assert stack.stored("t-legacy") == (None, None)


@pytest.mark.parametrize(
    "outcome", [o for o in TurnOutcome if o is not TurnOutcome.ANSWERED], ids=lambda o: o.value
)
def test_a_turn_that_did_not_end_as_an_answer_is_404_like_a_missing_one(stack, outcome):
    """S2: the thumbs are for answers (Q40). A viewer's own llm_error, blocked or capped turn is
    refused with the very 404 a missing turn gets, so it adds no way to tell them apart."""
    turn_id = stack.turn("t-not-an-answer", Role.VIEWER, outcome)

    mine = stack.client.post(
        URL.format(turn_id), json={"rating": "down", "note": NOTE}, headers=stack.auth(Role.VIEWER)
    )
    missing = stack.client.post(
        URL.format("t-missing"), json={"rating": "down"}, headers=stack.auth(Role.VIEWER)
    )

    assert mine.status_code == missing.status_code == 404
    assert mine.json() == missing.json()
    assert stack.stored(turn_id) == (None, None)


def test_no_sign_in_is_401_and_nothing_is_written(stack):
    stack.turn("t-anon", Role.OWNER)

    response = stack.client.post(URL.format("t-anon"), json={"rating": "up"})

    assert response.status_code == 401
    assert stack.stored("t-anon") == (None, None)


@pytest.mark.parametrize(
    "body",
    [
        {"rating": "sideways"},
        {},
        {"rating": "down", "note": "x" * 1001},
        {"rating": "up", "note": NOTE},
        {"rating": "down", "note": NOTE, "user_id": "someone-else"},
        {"rating": "down", "note": 5},
    ],
)
def test_a_bad_body_is_422_and_the_note_is_never_echoed(stack, body):
    turn_id = stack.turn("t-bad", Role.OWNER)

    response = stack.client.post(URL.format(turn_id), json=body, headers=stack.auth())

    assert response.status_code == 422
    assert "zorbaxquill" not in response.text and "7654321" not in response.text
    assert stack.stored(turn_id) == (None, None)


def test_a_note_of_exactly_1000_characters_is_accepted(stack):
    turn_id = stack.turn("t-1000", Role.OWNER)

    response = stack.client.post(
        URL.format(turn_id), json={"rating": "down", "note": "n" * 1000}, headers=stack.auth()
    )

    assert response.status_code == 204
    assert stack.stored(turn_id)[1] == "n" * 1000


def test_a_turn_id_that_cannot_be_one_of_ours_is_422_before_any_lookup(stack):
    response = stack.client.post(
        URL.format("x" * 40), json={"rating": "up"}, headers=stack.auth()
    )

    assert response.status_code == 422


def test_the_note_is_not_on_a_log_line_and_the_ledger_file_holds_it_only_as_ciphertext(
    stack, caplog
):
    turn_id = stack.turn("t-npi", Role.OWNER)

    with caplog.at_level(logging.DEBUG):
        stack.client.post(
            URL.format(turn_id), json={"rating": "down", "note": NOTE}, headers=stack.auth()
        )
        stack.client.post(
            URL.format(turn_id), json={"rating": "down", "note": "z" * 2000}, headers=stack.auth()
        )

    assert "zorbaxquill" not in caplog.text and "7654321" not in caplog.text
    engine = DatabaseSession.get_engine()
    with engine.connect() as conn:
        raw = conn.exec_driver_sql("SELECT feedback_note_ct FROM agent_turns").scalar_one()
    assert isinstance(raw, bytes) and b"zorbaxquill" not in raw
    db = config.DB_PATH
    for path in (db, db.with_name(db.name + "-wal")):
        if path.exists():
            assert b"zorbaxquill" not in path.read_bytes()


def test_a_use_case_refusal_is_a_422_not_a_500():
    from loan_manager.application.use_cases.agent.record_answer_feedback import (
        InvalidFeedbackError,
    )

    def refuse(*args):
        raise InvalidFeedbackError("fixed")

    container = SimpleNamespace(
        identity_provider=lambda: SimpleNamespace(
            verify=lambda token: SimpleNamespace(user_id="u", email="e")
        ),
        memberships=lambda: SimpleNamespace(
            for_user=lambda uid: Membership("u", "o", "O", Role.VIEWER, True)
        ),
        get_record_answer_feedback=lambda: SimpleNamespace(execute=refuse),
    )
    client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )

    response = client.post(
        URL.format("t1"), json={"rating": "down"}, headers={"Authorization": "Bearer x"}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"


def test_the_route_is_documented_with_its_204_and_its_errors(stack):
    document = stack.client.get("/api/openapi.json").json()

    operation = document["paths"]["/api/agent/turns/{turn_id}/feedback"]["post"]
    assert set(operation["responses"]) >= {"204", "401", "404", "422"}
    schema = document["components"]["schemas"]["FeedbackRequest"]
    assert schema["properties"]["note"]["anyOf"][0]["maxLength"] == 1000
    assert schema["additionalProperties"] is False
