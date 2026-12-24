"""A deposit's changes go to Approvals (Q222, Q223). Made-up data only."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from tests.api.test_api_calculations_reports import stack  # noqa: F401 - the fixture
from tests.api.test_api_deposits_reports import (  # noqa: F401 - `s` is a fixture
    DEP1,
    DEP2,
    _act,
    _figures,
    _report,
    _save,
    _send,
    s,
)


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


@pytest.mark.parametrize(
    ("days", "figures", "new_dates"),
    [
        # 125,000 x 12% x 90 / 365 = 3,699 (whole rupees); commission at 1.8% = 555
        (90, [3699, 370, 3329, 555, 3144], (date(2026, 8, 1), date(2026, 10, 30))),
        (0, [0, 0, 0, 0, 0], (date(2026, 1, 1), date(2026, 8, 1))),  # same day keeps the dates
    ],
)
def test_modify_a_waiting_extension_recalculates_and_approval_writes_it(s, days, figures, new_dates):
    before = _deposit(s)
    body = {"reference_ids": [DEP1], "extension_period": 3, "interest_rate": "12"}
    report_id = _post(s, "/api/deposits/extend", body).json()["report_id"]
    saved = _save(
        s,
        _report(s, report_id),
        extension_period=days,
        extension_period_unit="days",
        tds_flag=True,
        interest_rate="12",
        commission_rate="1.8",
    )
    assert saved.status_code == 200, saved.text
    row = saved.json()["records"][0]
    assert _figures(row) == [D(x) for x in figures]
    dates = (row["post_extension_giving_date"], row["post_extension_due_date"])
    assert dates == tuple(d.isoformat() for d in new_dates)
    assert saved.json()["moves_due_dates"] is True
    assert _deposit(s).due_date == before.due_date  # nothing is written before approval
    _decide(s, report_id, "approve")
    after = _deposit(s)
    assert (after.giving_date, after.due_date) == new_dates
    assert after.amount == before.amount


def _extend(s, *refs):
    body = {"reference_ids": list(refs), "extension_period": 3, "interest_rate": "12"}
    return _post(s, "/api/deposits/extend", body)


def _pending(s):
    with s.container.get_uow() as uow:
        return {str(r.report_id) for r in uow.reports.get_all_pending()}


def test_a_deposit_in_a_waiting_interest_report_cannot_be_extended(s):
    """The owner would approve interest worked out on dates that the extension moves."""
    interest = _send(s, refs=(DEP1,)).json()["report_id"]

    answer = _extend(s, DEP1)

    assert (answer.status_code, answer.json()["code"]) == (409, "deposit_in_pending_report")
    assert _pending(s) == {interest}
    _decide(s, interest, "approve")
    assert _extend(s, DEP1).status_code == 202


def test_a_rejected_interest_report_frees_the_deposit(s):
    interest = _send(s, refs=(DEP1,)).json()["report_id"]
    assert _extend(s, DEP1).status_code == 409
    _decide(s, interest, "reject")
    assert _extend(s, DEP1).status_code == 202


def test_a_second_extension_of_a_waiting_deposit_is_refused(s):
    first = _extend(s, DEP1).json()["report_id"]
    assert _extend(s, DEP1).status_code == 409
    assert _pending(s) == {first}


def test_one_waiting_deposit_stops_the_whole_request_and_another_is_free(s):
    interest = _send(s, refs=(DEP1,)).json()["report_id"]
    assert _extend(s, DEP2, DEP1).status_code == 409
    assert _pending(s) == {interest}
    assert _extend(s, DEP2).status_code == 202
