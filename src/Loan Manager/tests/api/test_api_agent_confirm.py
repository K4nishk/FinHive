"""Lane ASK-WEB (Q197), slice 2: a change Ask FinHive drafts is a PROPOSAL the person confirms.

`POST /api/agent/turns` drafts the change as a PENDING report (the desktop's own PROPOSE tools)
and says so; nothing in the ledger moves. `POST /api/agent/turns/{id}/confirm` applies it
through the same use case as `POST /api/approvals/{id}/approve` (`If-Match`, still pending, no
conflict, an audit line), and `.../cancel` rejects it. These tests use an EXTENSION, which by hand
only the owner applies; a new security or an edit a bookkeeper may confirm too
(test_api_agent_confirm_by_hand.py). Real app, real Container, real turn graph; only the model is
faked.
"""

# ruff: noqa: F811 - `stack` is a fixture imported from test_api_agent_ask, then used as a parameter
from __future__ import annotations

import logging
from datetime import date

import pytest
from loan_manager.application.interfaces.identity import Role
from loan_manager.infrastructure.database.models import ReportModel, SecurityModel
from loan_manager.infrastructure.database.session import DatabaseSession

from .test_api_agent_ask import (  # noqa: F401 - `stack` is a fixture
    CHANGE,
    EXTEND_CALL,
    NAME,
    REF,
    URL,
    fake,
    rec,
    stack,
)

ORIGINAL_DUE = date(2026, 4, 1)
EXTENDED_DUE = date(2026, 7, 1)  # three months on


def due_date(ref: str = REF) -> date:
    with DatabaseSession.get_session() as session:
        return session.query(SecurityModel).filter(SecurityModel.reference_id == ref).one().due_date


def report_row(report_id: str) -> tuple[str, str | None]:
    with DatabaseSession.get_session() as session:
        row = session.query(ReportModel).filter(ReportModel.report_id == report_id).one()
        return row.status, row.decided_by


def draft(stack, role=Role.OWNER) -> dict:
    stack.use(fake(EXTEND_CALL, rec("I drafted that extension. It waits for your confirmation.")))
    got = stack.ask(CHANGE, role)
    assert got.status_code == 200
    return got.json()


def decide(stack, action: str, turn_id: str, version: int | str | None, role=Role.OWNER):
    headers = stack.auth(role)
    if version is not None:
        headers["If-Match"] = f'"v{version}"' if isinstance(version, int) else version
    return stack.client.post(f"{URL}/{turn_id}/{action}", headers=headers)


# ---- a proposal changes nothing until it is confirmed --------------------------------------


def test_a_drafted_change_is_pending_and_the_security_has_not_moved(stack):
    body = draft(stack)

    proposal = body["proposal"]
    assert proposal["status"] == "pending"
    assert proposal["report_id"] in {r for r, _ in stack.reports()}
    assert proposal["records"][0]["reference_id"] == REF
    assert body["can_confirm"] is True
    assert due_date() == ORIGINAL_DUE  # nothing happened yet
    assert [s for _, s in stack.reports()] == ["Pending"]


def test_confirm_applies_the_change_through_the_approval_and_records_who_decided(stack):
    body = draft(stack)

    got = decide(stack, "confirm", body["turn_id"], body["proposal"]["row_version"])

    assert got.status_code == 200
    assert got.json()["status"] == "approved"
    assert got.json()["report_id"] == body["proposal"]["report_id"]
    assert got.headers["etag"] == f'"v{got.json()["row_version"]}"'
    assert due_date() == EXTENDED_DUE
    status, decided_by = report_row(body["proposal"]["report_id"])
    assert (status, decided_by) == ("Approved", stack.user_ids[Role.OWNER])  # the audit line


def test_cancel_rejects_the_proposal_and_the_security_never_moves(stack):
    body = draft(stack)

    got = decide(stack, "cancel", body["turn_id"], body["proposal"]["row_version"])

    assert got.status_code == 200 and got.json()["status"] == "rejected"
    assert due_date() == ORIGINAL_DUE
    assert report_row(body["proposal"]["report_id"]) == ("Declined", stack.user_ids[Role.OWNER])


# ---- only a role that may make the change can confirm it ---------------------------------


def test_a_bookkeepers_proposal_waits_for_the_owner_and_the_bookkeeper_cannot_confirm_it(stack):
    body = draft(stack, Role.BOOKKEEPER)

    assert body["proposal"]["status"] == "pending"
    assert body["can_confirm"] is False
    for action in ("confirm", "cancel"):
        version = body["proposal"]["row_version"]
        got = decide(stack, action, body["turn_id"], version, Role.BOOKKEEPER)
        assert got.status_code == 403
        assert got.json()["code"] == "forbidden"
    assert due_date() == ORIGINAL_DUE
    assert [s for _, s in stack.reports()] == ["Pending"]  # still in the owner's queue


def test_a_viewer_cannot_confirm_or_cancel_anything(stack):
    body = draft(stack)

    for action in ("confirm", "cancel"):
        got = decide(stack, action, body["turn_id"], body["proposal"]["row_version"], Role.VIEWER)
        assert got.status_code == 403
    assert due_date() == ORIGINAL_DUE


def test_the_owner_cannot_confirm_a_turn_someone_else_asked_and_it_looks_like_no_turn(stack):
    body = draft(stack, Role.BOOKKEEPER)

    theirs = decide(stack, "confirm", body["turn_id"], body["proposal"]["row_version"])
    missing = decide(stack, "confirm", "t-missing", 1)

    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert due_date() == ORIGINAL_DUE


def test_a_question_that_drafted_nothing_has_nothing_to_confirm(stack):
    stack.use(fake(rec("There is one security.")))
    body = stack.ask("How many securities are there?").json()

    assert decide(stack, "confirm", body["turn_id"], 1).status_code == 404


# ---- the same checks as the approval route ---------------------------------------------------


def test_a_stale_version_is_409_and_changes_nothing(stack):
    body = draft(stack)
    stale = body["proposal"]["row_version"] + 5

    got = decide(stack, "confirm", body["turn_id"], stale)

    assert got.status_code == 409 and got.json()["code"] == "edit_conflict"
    assert got.json()["current_version"] == body["proposal"]["row_version"]
    assert due_date() == ORIGINAL_DUE
    assert [s for _, s in stack.reports()] == ["Pending"]


@pytest.mark.parametrize("header", [None, 'W/"v1"', "*", "v1", '"v1", "v2"'])
def test_a_missing_or_malformed_if_match_is_428(stack, header):
    body = draft(stack)

    got = decide(stack, "confirm", body["turn_id"], header)

    assert got.status_code == 428
    assert due_date() == ORIGINAL_DUE


def test_a_proposal_cannot_be_confirmed_twice(stack):
    body = draft(stack)
    first = decide(stack, "confirm", body["turn_id"], body["proposal"]["row_version"])

    again = decide(stack, "confirm", body["turn_id"], first.json()["row_version"])

    assert again.status_code == 409 and again.json()["code"] == "not_pending"
    assert due_date() == EXTENDED_DUE  # extended once, not twice


def test_a_proposal_the_queue_already_decided_cannot_be_confirmed_from_the_card(stack):
    body = draft(stack)
    owner = stack.auth(Role.OWNER)
    rejected = stack.client.post(
        f"/api/approvals/{body['proposal']['report_id']}/reject",
        headers={**owner, "If-Match": f'"v{body["proposal"]["row_version"]}"'},
    )
    assert rejected.status_code == 200

    got = decide(stack, "confirm", body["turn_id"], rejected.json()["row_version"])

    assert got.status_code == 409 and got.json()["code"] == "not_pending"
    assert due_date() == ORIGINAL_DUE


def test_a_second_change_to_a_security_that_already_has_a_pending_one_is_not_drafted(stack):
    first, second = draft(stack), draft(stack)

    assert first["proposal"] is not None
    assert (
        second["proposal"] is None
    )  # the propose tool refuses it: the security is already pending
    assert [s for _, s in stack.reports()] == ["Pending"]
    confirmed = decide(stack, "confirm", first["turn_id"], first["proposal"]["row_version"])
    assert confirmed.status_code == 200


def test_a_confirm_leaves_no_name_in_a_log_line_or_an_error_body(stack, caplog):
    body = draft(stack)
    caplog.set_level(logging.DEBUG)

    refused = decide(stack, "confirm", body["turn_id"], body["proposal"]["row_version"] + 1)
    done = decide(stack, "confirm", body["turn_id"], body["proposal"]["row_version"])

    assert refused.status_code == 409 and done.status_code == 200
    assert NAME not in caplog.text and NAME not in refused.text
