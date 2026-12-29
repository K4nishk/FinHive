"""Deposits reports (Q211 and the owner's math of 2026-12-23), through the real Container:
calculate, send, modify, approve, revert. The deposits and the securities must not change.
Made-up data only.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal as D

import pytest
from finhive_app.application.interfaces.identity import Role
from finhive_app.domain.entities.report import Report
from finhive_app.domain.value_objects.report_id import ReportId
from finhive_app.domain.value_objects.status import CalculationMode, ReportList, ReportStatus

from tests.api.test_api_calculations_reports import (
    REF1,
    _security,
    calc,
    generate,
    stack,  # noqa: F401 - the fixture
)

DEP1, DEP2, DEP3 = "D2026_05_1", "D2026_05_2", "D2026_05_3"
INPUTS = {
    "list_name": "deposits",
    "mode": "Daily",
    "interest_rate": "12",
    "commission_rate": "1.8",
    "extension_period": 90,
    "tds_flag": True,
}


@pytest.fixture
def s(stack):  # noqa: F811
    with stack.container.get_uow() as uow:
        uow.deposits.add(_security(DEP1, 125_000, borrower="ravi mehta"))
        uow.deposits.add(_security(DEP2, 100_000, borrower="asha nair"))
        uow.deposits.add(_security(DEP3, 50_000, borrower="ravi mehta", active=False))
        uow.commit()
    return stack


def _send(s, refs=(DEP1, DEP2), role=Role.OWNER, **kw):
    body = {**INPUTS, "records": [{"reference_id": r} for r in refs], **kw}
    return generate(s, body, role)


def _report(s, report_id):
    answer = s.client.get(f"/api/approvals/{report_id}", headers=s.auth())
    assert answer.status_code == 200
    return answer.json()


def _act(s, report_id, action, version):
    return s.client.post(
        f"/api/approvals/{report_id}/{action}",
        json={},
        headers={**s.auth(), "If-Match": f'"v{version}"'},
    )


def _rows(s):
    with s.container.get_uow() as uow:
        return {
            str(r.reference_id): (r.giving_date, r.due_date, r.status, int(r.amount), r.row_version)
            for records in (uow.securities, uow.deposits)
            for r in records.get_all_active()
        }


def _figures(line):
    keys = ("interest_amount", "tds_amount", "chq_amount", "commission_amount", "balance_amount")
    return [D(line[key]) for key in keys]


def test_the_calculator_uses_the_deposits_and_their_math(s):
    lines = calc(s, INPUTS).json()["lines"]
    assert [line["reference_id"] for line in lines] == [DEP1, DEP2]  # no security, none inactive
    assert _figures(lines[0]) == [3699, 370, 3329, 555, 3144]
    assert all(line["post_extension_due_date"] is None for line in lines)


def test_the_borrower_filter_and_the_ticked_rows_pick_deposits(s):
    one = calc(s, {**INPUTS, "filters": {"borrower_name": "Ravi Mehta"}}).json()["lines"]
    assert [line["reference_id"] for line in one] == [DEP1]
    ticked = calc(s, {**INPUTS, "reference_ids": [DEP2]}).json()["lines"]
    assert [line["reference_id"] for line in ticked] == [DEP2]
    both = {**INPUTS, "filters": {"borrower_name": "ravi mehta"}, "reference_ids": [DEP2]}
    assert calc(s, both).json()["lines"] == []


def test_a_securities_calculation_is_as_before(s):
    body = {k: v for k, v in INPUTS.items() if k != "list_name"}
    line = calc(s, {**body, "reference_ids": [REF1]}).json()["lines"][0]
    assert _figures({**line, "balance_amount": 0})[:4] == [30_000, 3_000, 27_000, 4_500]
    assert line["balance_amount"] is None and line["post_extension_due_date"] is not None


@pytest.mark.parametrize(
    ("refs", "kw"),
    [((REF1,), {}), ((DEP1,), {"list_name": "securities"}), ((DEP3,), {}), ((DEP1, REF1), {})],
)
def test_a_report_never_mixes_the_lists(s, refs, kw):
    assert _send(s, refs, **kw).status_code == 422


def test_a_viewer_cannot_send_one(s):
    assert _send(s, role=Role.VIEWER).status_code == 403


def test_approve_locks_the_figures_and_moves_no_date_and_revert_undoes_only_the_report(s):
    before = _rows(s)
    report_id = _send(s).json()["report_id"]
    report = _report(s, report_id)
    assert report["list_name"] == "deposits"
    assert _figures(report["records"][0]) == [3699, 370, 3329, 555, 3144]

    approved = _act(s, report_id, "approve", report["row_version"])
    assert approved.status_code == 200, approved.text
    after = _report(s, report_id)
    assert after["status"] == "approved" and after["records"] == report["records"]
    assert _rows(s) == before

    reverted = _act(s, report_id, "revert", after["row_version"])
    assert reverted.status_code == 200, reverted.text
    assert _rows(s) == before


def _save(s, report, **change):
    row = report["records"][0]
    body = {
        "record_id": row["id"],
        "extension_period": row["extension_period"],
        "extension_period_unit": row["extension_period_unit"],
        "tds_flag": row["tds_flag"],
        **change,
    }
    return s.client.put(
        f"/api/reports/{report['report_id']}/records",
        json={"rows": [body]},
        headers={**s.auth(), "If-Match": f'"v{report["row_version"]}"'},
    )


def test_modify_sets_each_rate_on_its_own(s):
    """Q113's one total is a securities rule. In the demo the owner checked, 0.15 -> 0.2 a month
    changes the commission and leaves the interest."""
    report = _report(s, _send(s).json()["report_id"])
    saved = _save(s, report, interest_rate="12", commission_rate="2.4")
    assert saved.status_code == 200, saved.text
    row = saved.json()["records"][0]
    assert _figures(row) == [3699, 370, 3329, 740, 2959]
    assert (D(row["original_commission_rate"]), D(row["commission_rate"])) == (D("1.8"), D("2.4"))
    assert row["post_extension_due_date"] is None

    saved = _save(s, saved.json(), extension_period=3, extension_period_unit="months")
    assert _figures(saved.json()["records"][0]) == [3750, 375, 3375, 750, 3000]
    assert saved.json()["mode"] == "Both"


def test_modify_refuses_an_interest_rate_above_100(s):
    report = _report(s, _send(s).json()["report_id"])
    refused = _save(s, report, interest_rate="101", commission_rate="0")
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["code"] == "rate_out_of_range"


def test_the_one_row_edit_keeps_the_commission_rate(s):
    report = _report(s, _send(s).json()["report_id"])
    row = report["records"][0]
    edited = s.client.patch(
        f"/api/reports/{report['report_id']}/records/{row['id']}",
        json={"interest_rate": "6"},
        headers={**s.auth(), "If-Match": f'"v{row["row_version"]}"'},
    )
    assert edited.status_code == 200, edited.text
    assert _figures(edited.json()) == [1849, 185, 1664, 555, 1294]


def test_a_deleted_deposit_is_named_before_approval(s):
    report_id = _send(s).json()["report_id"]
    with s.container.get_uow() as uow:
        uow.deposits.delete(DEP1)
        uow.commit()
    answer = _act(s, report_id, "approve", _report(s, report_id)["row_version"])
    assert answer.status_code == 409 and DEP1 in answer.text


def test_the_list_says_which_reports_are_about_deposits(s):
    first, second = _send(s).json()["report_id"], generate(s).json()["report_id"]
    items = s.client.get("/api/reports?status=all", headers=s.auth()).json()["items"]
    assert {i["report_id"]: i["list_name"] for i in items} == {
        first: "deposits",
        second: "securities",
    }


def test_a_deposits_report_can_only_be_a_calculation():
    with pytest.raises(ValueError, match="cannot be Delete"):
        Report(
            id=None,
            report_id=ReportId.build("20260515", 1),
            report_mode=CalculationMode.DELETE,
            status=ReportStatus.PENDING,
            records=[],
            created_at=datetime(2026, 5, 15),
            updated_at=datetime(2026, 5, 15),
            list_name=ReportList.DEPOSITS,
        )


def test_the_dates_of_the_made_up_rows_are_what_the_tests_think(s):
    assert _rows(s)[DEP1][:2] == (date(2026, 1, 1), date(2026, 8, 1))


def test_both_lists_say_which_reports_move_due_dates(s):
    """A queue item has no rows, so the server says it: interest only, or an extension."""
    interest = _send(s, refs=(DEP2,)).json()["report_id"]  # not DEP1: it could not be extended
    securities = generate(s).json()["report_id"]
    extension = s.client.post(
        "/api/deposits/extend",
        json={"reference_ids": [DEP1], "extension_period": 3, "interest_rate": "12"},
        headers=s.auth(),
    ).json()["report_id"]
    expected = {interest: False, securities: True, extension: True}
    for url in ("/api/reports?status=all", "/api/approvals"):
        items = s.client.get(url, headers=s.auth()).json()["items"]
        assert {i["report_id"]: i["moves_due_dates"] for i in items} == expected, url
    assert _report(s, extension)["moves_due_dates"] is True
