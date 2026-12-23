"""A deposit's changes go to Approvals (Q222, Q223). Made-up data only."""

from __future__ import annotations

from tests.api.test_api_calculations_reports import stack  # noqa: F401 - the fixture
from tests.api.test_api_deposits_reports import DEP1, _act, _report, s  # noqa: F401


def _deposit(s):
    with s.container.get_uow() as uow:
        return uow.deposits.get_by_reference_id(DEP1)


def _post(s, url, body):
    return s.client.post(url, json=body, headers=s.auth())


def _decide(s, report_id, action):
    answer = _act(s, report_id, action, _report(s, report_id)["row_version"])
    assert answer.status_code == 200, answer.text


def test_extend_waits_then_approval_moves_the_date_and_undo_restores_it(s):
    before = _deposit(s)
    answer = _post(
        s,
        "/api/deposits/extend",
        {"reference_ids": [DEP1], "extension_period": 3, "interest_rate": "12"},
    )
    assert answer.status_code == 202, answer.text
    assert _deposit(s).due_date == before.due_date
    report_id = answer.json()["report_id"]
    _decide(s, report_id, "approve")
    assert _deposit(s).giving_date == before.due_date
    assert _deposit(s).due_date > before.due_date
    _decide(s, report_id, "revert")
    assert (_deposit(s).giving_date, _deposit(s).due_date) == (before.giving_date, before.due_date)


def test_paid_off_waits_then_approval_archives_and_undo_brings_it_back(s):
    answer = _post(
        s,
        f"/api/deposits/{DEP1}/paid-off",
        {"paidoff_date": _deposit(s).due_date.isoformat(), "interest_rate": "12"},
    )
    assert answer.status_code == 201, answer.text
    assert _deposit(s).is_active
    report_id = answer.json()["report_id"]
    _decide(s, report_id, "approve")
    assert not _deposit(s).is_active
    _decide(s, report_id, "revert")
    assert _deposit(s).is_active
    assert _deposit(s).status.value != "Paidoff"
