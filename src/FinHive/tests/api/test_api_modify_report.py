"""Wave 4, lane W-M: modify a pending report (decisions Q63 to Q81, Q98; W-A N5).

`PUT /api/reports/{id}/records` saves the Period, Unit and TDS of a pending report's rows in one
transaction, with `If-Match` on the report. Period 0 is "Same day" (Q67): a record only, so an
approval leaves the security's dates and status alone (Q68, Q79). Approve, reject and revert record
who decided. Through the real Container and the real use cases on a throwaway ledger.
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

import pytest
from finhive_app import config
from finhive_app.application.dtos.report_dto import ReportRecordUpdateDTO
from finhive_app.application.interfaces.identity import Role
from finhive_app.application.use_cases.reports import approve_report as approve_module
from finhive_app.application.use_cases.reports import update_report_records as update_module
from finhive_app.application.use_cases.reports.approve_report import ApproveReport
from finhive_app.application.use_cases.reports.get_reports import (
    UpdateReportRecord,
    recalculate_record,
)
from finhive_app.application.use_cases.reports.undo_approved_report import UndoApprovedReport
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportStatus,
    SecurityStatus,
)
from finhive_app.infrastructure.auth.models import MembershipModel
from finhive_app.infrastructure.database.models import ReportModel, ReportRecordModel
from finhive_app.infrastructure.database.session import DatabaseSession

from tests.postgres_support import ledger_rows

from . import test_api_approval_actions as base
from .test_api_approval_actions import (
    AMOUNT,
    DEPOSITOR,
    EMAILS,
    GROUP,
    NAME,
    REF_A,
    REF_B,
    REF_C,
    _wait_for,
    act,
    add_report,
    add_securities,
    etag,
    report,
    security,
    snapshot,
)

stack = base.stack  # the fixture of the approval tests: same ledger, same three sign-ins

REF_D = "2026_05_004"


# ---- helpers ---------------------------------------------------------------------------


def put(stack, rid, rows, version="current", role=Role.OWNER, body=None):
    headers = dict(stack.auth(role))
    if version == "current":
        version = etag(stack, rid)
    if version is not None:
        headers["If-Match"] = version
    return stack.client.put(
        f"/api/reports/{rid}/records", json=body if body is not None else {"rows": rows},
        headers=headers,
    )


def row(record, period=None, unit=None, tds=None, interest_rate=None, commission_rate=None) -> dict:
    sent = {
        "record_id": record.id,
        "extension_period": record.extension_period if period is None else period,
        "extension_period_unit": unit or record.extension_period_unit.value,
        "tds_flag": record.tds_flag if tds is None else tds,
    }
    if interest_rate is not None:  # Q113: the row's own split of the report's total rate
        sent["interest_rate"] = interest_rate
    if commission_rate is not None:
        sent["commission_rate"] = commission_rate
    return sent


def money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def interest(rate: str, period: int, divisor: int) -> Decimal:
    """The sum written out in the test, apart from InterestCalculator: amount x rate x n / d."""
    return money(Decimal(AMOUNT) * Decimal(rate) * Decimal(period) / Decimal(divisor))


def two_security_report(stack, **kw):
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B), **kw)
    first, second = sorted(report(stack, rid).records, key=lambda r: r.id)
    return rid, first, second


def me(stack, role=Role.OWNER) -> str:
    return stack.client.get("/api/me", headers=stack.auth(role)).json()["user_id"]


def dump() -> list[tuple]:
    """Every stored byte of the ledger and the report tables (not the sign-in and metrics
    tables, which every request writes to). Equal before and after means nothing was written."""
    return ledger_rows(
        DatabaseSession.get_engine(),
        ("securities", "security_history", "reports", "report_records"),
    )


def stored_report(stack, rid) -> ReportModel:
    with stack.container.get_uow() as uow:
        model = uow.session.query(ReportModel).filter_by(report_id=rid).one()
        uow.session.expunge(model)
        return model


# ---- the happy path --------------------------------------------------------------------


def test_a_save_works_each_changed_row_out_again_and_answers_with_the_report(stack):
    rid, first, second = two_security_report(stack)
    before_version = stored_report(stack, rid).row_version

    r = put(stack, rid, [row(first, period=10, unit="days"), row(second, tds=True)])

    assert r.status_code == 200, r.text
    body = r.json()
    one, two = sorted(body["records"], key=lambda x: x["id"])
    # 3 months -> 10 days: interest and commission use the days formula, whatever TDS says (Q77)
    assert Decimal(one["interest_amount"]) == interest("12", 10, 36000)
    assert Decimal(one["commission_amount"]) == interest("6", 10, 36000)
    assert (one["tds_amount"], one["chq_amount"]) == (
        "0.00",
        str(interest("12", 10, 36000)),
    )
    assert one["post_extension_giving_date"] == "2026-04-01"  # the old due date
    assert one["post_extension_due_date"] == "2026-04-11"
    assert (one["original_period"], one["original_unit"], one["original_tds"]) == (
        3,
        "months",
        False,
    )
    # TDS ticked on the other row: only its TDS amount and cheque change
    tds = money(interest("12", 3, 1200) * Decimal("0.1"))
    assert Decimal(two["tds_amount"]) == tds
    assert Decimal(two["chq_amount"]) == interest("12", 3, 1200) - tds
    assert Decimal(two["commission_amount"]) == interest("6", 3, 1200)
    assert two["post_extension_due_date"] == "2026-07-01"
    assert (two["original_period"], two["original_unit"], two["original_tds"]) == (
        3,
        "months",
        False,
    )
    assert (one["interest_rate"], one["commission_rate"]) == ("12.00", "6.00")  # never change
    # the report: version raised once, ETag follows, who and when, the label is Both (Q71)
    assert body["row_version"] == before_version + 1
    assert r.headers["etag"] == f'"v{body["row_version"]}"'
    assert body["mode"] == "Both"
    assert body["status"] == "pending"
    assert body["modified_by_role"] == "owner"  # Q98: the role, never the user id
    assert body["modified_at"] is not None
    assert body["decided_by_role"] is None
    assert "modified_by" not in body and "decided_by" not in body
    assert stored_report(stack, rid).modified_by == me(stack)  # the ledger keeps the id


def test_the_saved_rows_are_what_the_records_list_and_the_approval_read_give(stack):
    rid, first, second = two_security_report(stack)
    put(stack, rid, [row(first, period=10, unit="days")])

    listed = stack.client.get(f"/api/reports/{rid}/records", headers=stack.auth()).json()["items"]
    read = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()

    assert [x["original_period"] for x in listed] == [3, None]
    assert [x["original_unit"] for x in listed] == ["months", None]
    assert read["modified_by_role"] == "owner" and "modified_by" not in read
    assert {x["id"] for x in read["records"]} == {x["id"] for x in listed}
    assert [x["original_period"] for x in sorted(read["records"], key=lambda x: x["id"])] == [
        3,
        None,
    ]


def test_a_bookkeeper_may_save_and_the_response_names_the_bookkeeper_role(stack):
    rid, first, _second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=4)], role=Role.BOOKKEEPER)

    assert r.status_code == 200
    assert r.json()["modified_by_role"] == "bookkeeper"
    assert stored_report(stack, rid).modified_by == me(stack, Role.BOOKKEEPER)


def test_commission_follows_the_commission_rate_whatever_tds_says(stack):
    """Q77: ticking TDS adds only the TDS amount; unticking removes only that."""
    rid, first, _second = two_security_report(stack)

    ticked = put(stack, rid, [row(first, tds=True)]).json()["records"][0]
    unticked = put(stack, rid, [row(first, tds=False)]).json()["records"][0]

    assert ticked["commission_amount"] == unticked["commission_amount"] == str(
        interest("6", 3, 1200)
    )
    assert Decimal(ticked["tds_amount"]) > 0 and unticked["tds_amount"] == "0.00"


def test_the_first_change_is_kept_and_a_later_one_never_replaces_it(stack):
    rid, first, second = two_security_report(stack)
    put(stack, rid, [row(first, period=10, unit="days", tds=True)])

    after = put(stack, rid, [row(first, period=20, unit="days", tds=False)]).json()
    one, two = sorted(after["records"], key=lambda x: x["id"])

    assert (one["extension_period"], one["extension_period_unit"]) == (20, "days")
    assert (one["original_period"], one["original_unit"], one["original_tds"]) == (
        3,
        "months",
        False,
    )
    assert (two["original_period"], two["original_unit"], two["original_tds"]) == (
        None,
        None,
        None,
    )


def test_a_row_sent_as_it_already_is_is_left_alone(stack):
    rid, first, second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=10, unit="days"), row(second)])

    one, two = sorted(r.json()["records"], key=lambda x: x["id"])
    assert one["row_version"] == 2 and two["row_version"] == 1
    assert two["original_period"] is None


def test_a_save_that_changes_nothing_writes_nothing(stack):
    rid, first, second = two_security_report(stack)
    before = dump()
    version = stored_report(stack, rid).row_version

    r = put(stack, rid, [row(first), row(second)])

    assert r.status_code == 200
    assert r.json()["row_version"] == version and r.json()["modified_by_role"] is None
    assert r.json()["modified_at"] is None
    assert dump() == before


# ---- the label (Q71) -------------------------------------------------------------------


def test_rows_that_are_all_in_one_unit_keep_the_reports_label(stack):
    rid, first, second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=5), row(second, period=6)])

    assert r.json()["mode"] == "Monthly"


def test_a_daily_report_that_gets_a_month_row_becomes_both(stack):
    rid, first, _second = two_security_report(stack, mode=CalculationMode.DAILY)

    r = put(stack, rid, [row(first, period=2, unit="months")])

    assert r.json()["mode"] == "Both"


def test_a_monthly_report_whose_rows_all_become_days_becomes_daily(stack):
    """Q103: the label follows the units the rows hold after the save."""
    rid, first, second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=10, unit="days"), row(second, period=5, unit="days")])

    assert r.json()["mode"] == "Daily"


def test_a_report_that_became_both_goes_back_to_monthly_when_every_row_is_in_months_again(stack):
    rid, first, _second = two_security_report(stack)
    assert put(stack, rid, [row(first, period=10, unit="days")]).json()["mode"] == "Both"

    r = put(stack, rid, [row(first, period=3, unit="months")])

    assert r.status_code == 200 and r.json()["mode"] == "Monthly"


def test_a_daily_report_whose_rows_all_hold_months_becomes_monthly(stack):
    rid, first, second = two_security_report(stack, mode=CalculationMode.DAILY)

    r = put(stack, rid, [row(first, period=2, unit="months"), row(second, period=2, unit="months")])

    assert r.json()["mode"] == "Monthly"


@pytest.mark.parametrize("mode", [CalculationMode.PAIDOFF, CalculationMode.DELETE])
def test_a_save_refused_for_the_kind_leaves_its_label_alone(stack, mode):
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B), mode=mode)
    first, _second = sorted(report(stack, rid).records, key=lambda r: r.id)

    r = put(stack, rid, [row(first, period=10, unit="days")])

    assert r.status_code == 409 and r.json()["code"] == "mode_not_modifiable"
    assert stored_report(stack, rid).report_mode == mode.value


def test_a_delete_report_keeps_its_label_when_a_row_is_patched(stack):
    """Q103: Delete and Paid-off keep their label. The row PATCH still takes a Delete report's
    row (it did before this lane); it never relabels it."""
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B), mode=CalculationMode.DELETE)
    first, _second = sorted(report(stack, rid).records, key=lambda r: r.id)

    patched = patch_row(
        stack, rid, first, {"extension_period": 10, "extension_period_unit": "days"}
    )

    assert patched.status_code == 200, patched.text
    assert stored_report(stack, rid).report_mode == CalculationMode.DELETE.value


# ---- period 0, "Same day" (Q67, Q68, Q79) ----------------------------------------------


def test_period_0_keeps_the_amount_zeroes_the_money_and_keeps_the_dates(stack):
    rid, first, _second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=0, tds=True)])

    assert r.status_code == 200, r.text
    one = sorted(r.json()["records"], key=lambda x: x["id"])[0]
    assert one["amount"] == AMOUNT
    assert (
        one["interest_amount"],
        one["commission_amount"],
        one["tds_amount"],
        one["chq_amount"],
    ) == ("0.00", "0.00", "0.00", "0.00")
    assert one["post_extension_giving_date"] == one["giving_date"] == "2026-01-01"
    assert one["post_extension_due_date"] == one["due_date"] == "2026-04-01"
    assert one["extension_period"] == 0 and one["tds_flag"] is True
    assert one["original_period"] == 3


def test_a_same_day_row_can_go_back_to_a_period(stack):
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, period=0)])

    r = put(stack, rid, [row(first, period=2)])

    one = sorted(r.json()["records"], key=lambda x: x["id"])[0]
    assert Decimal(one["interest_amount"]) == interest("12", 2, 1200)
    assert (one["post_extension_giving_date"], one["post_extension_due_date"]) == (
        "2026-04-01",
        "2026-06-01",
    )
    assert one["original_period"] == 3  # still the very first value


def test_the_row_patch_takes_period_0_too_and_a_new_report_never_does(stack):
    rid, first, _second = two_security_report(stack)

    patched = stack.client.patch(
        f"/api/reports/{rid}/records/{first.id}",
        json={"extension_period": 0},
        headers={**stack.auth(), "If-Match": '"v1"'},
    )
    created = stack.client.post(
        "/api/reports",
        json={
            "mode": "Monthly",
            "interest_rate": "12",
            "commission_rate": "6",
            "extension_period": 0,
            "records": [{"reference_id": REF_A}],
        },
        headers=stack.auth(),
    )

    assert patched.status_code == 200, patched.text
    assert patched.json()["interest_amount"] == "0.00"
    assert patched.json()["original_period"] == 3  # the single edit keeps the first values too
    assert created.status_code == 422


@pytest.mark.parametrize("period", [-1, 1000])
def test_a_period_outside_0_to_999_is_422(stack, period):
    rid, first, _second = two_security_report(stack)
    before = dump()

    r = put(stack, rid, [row(first, period=period)])

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert dump() == before


# ---- the body --------------------------------------------------------------------------


def rates_of(stack, rid) -> list[tuple[Decimal, Decimal]]:
    with stack.container.get_uow() as uow:
        rows = (
            uow.session.query(ReportRecordModel)
            .filter_by(report_id=rid)
            .order_by(ReportRecordModel.id)
            .all()
        )
        return [(r.interest_rate, r.commission_rate) for r in rows]


# ---- Q113: a row's interest rate may change; its commission is the total less the interest -----


def test_a_row_interest_rate_is_saved_with_commission_as_total_less_interest(stack):
    """Total 18 (12 + 6): row 1 becomes 13.5 + 4.5, row 2 stays 12 + 6. Q113 reverses Q78."""
    rid, first, second = two_security_report(stack)

    r = put(stack, rid, [row(first, interest_rate="13.5")])

    assert r.status_code == 200, r.text
    one, two = sorted(r.json()["records"], key=lambda x: x["id"])
    assert (Decimal(one["interest_rate"]), Decimal(one["commission_rate"])) == (
        Decimal("13.5"),
        Decimal("4.5"),
    )
    assert (Decimal(two["interest_rate"]), Decimal(two["commission_rate"])) == (12, 6)
    assert rates_of(stack, rid) == [
        (Decimal("13.5"), Decimal("4.5")),
        (Decimal("12"), Decimal("6")),
    ]
    # the amounts are worked out again from the new split, exactly, and the other row is untouched
    assert Decimal(one["interest_amount"]) == interest("13.5", 3, 1200)
    assert Decimal(one["commission_amount"]) == interest("4.5", 3, 1200)
    assert Decimal(one["chq_amount"]) == interest("13.5", 3, 1200)
    assert (two["interest_amount"], two["commission_amount"]) == ("300.00", "150.00")  # untouched
    assert one["row_version"] == 2 and two["row_version"] == 1


def test_a_rate_change_counts_as_a_modification(stack):
    rid, first, _second = two_security_report(stack)
    version = stored_report(stack, rid).row_version

    r = put(stack, rid, [row(first, interest_rate="10")], role=Role.BOOKKEEPER)

    body = r.json()
    assert r.status_code == 200
    assert body["row_version"] == version + 1 and r.headers["etag"] == f'"v{version + 1}"'
    assert body["modified_by_role"] == "bookkeeper" and body["modified_at"] is not None
    assert stored_report(stack, rid).modified_by == me(stack, Role.BOOKKEEPER)


def test_the_total_stays_the_same_across_repeated_rate_edits(stack):
    rid, first, _second = two_security_report(stack)

    put(stack, rid, [row(first, interest_rate="13.5")])
    again = put(stack, rid, [row(first, interest_rate="7.25")]).json()["records"][0]

    assert (Decimal(again["interest_rate"]), Decimal(again["commission_rate"])) == (
        Decimal("7.25"),
        Decimal("10.75"),
    )
    assert Decimal(again["interest_rate"]) + Decimal(again["commission_rate"]) == 18


@pytest.mark.parametrize("new, commission", [("0", "18"), ("18", "0")])
def test_the_interest_rate_may_be_zero_or_the_whole_total(stack, new, commission):
    rid, first, _second = two_security_report(stack)

    r = put(stack, rid, [row(first, interest_rate=new)])

    one = r.json()["records"][0]
    assert r.status_code == 200, r.text
    assert (Decimal(one["interest_rate"]), Decimal(one["commission_rate"])) == (
        Decimal(new),
        Decimal(commission),
    )
    assert Decimal(one["interest_amount"]) == interest(new, 3, 1200)
    assert Decimal(one["commission_amount"]) == interest(commission, 3, 1200)


@pytest.mark.parametrize("bad", ["18.01", "100", "19"])
def test_an_interest_rate_above_the_total_is_422_rate_out_of_range_and_nothing_is_saved(stack, bad):
    rid, first, second = two_security_report(stack)
    before = dump()

    r = put(stack, rid, [row(second, interest_rate="9"), row(first, interest_rate=bad)])

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert r.json()["errors"] == [
        {"loc": ["body", "rows", 1, "interest_rate"], "code": "rate_out_of_range"}
    ]
    assert dump() == before  # all or none: the valid row 0 was not written either


def test_a_negative_or_over_precise_interest_rate_is_422_and_nothing_is_saved(stack):
    rid, first, _second = two_security_report(stack)
    before = dump()

    for bad in ("-1", "12.345", "abc"):
        r = put(stack, rid, [row(first, interest_rate=bad)])
        assert r.status_code == 422 and r.json()["code"] == "validation_failed", bad
    assert dump() == before


def test_a_commission_rate_is_accepted_only_when_it_is_the_total_less_the_interest(stack):
    rid, first, second = two_security_report(stack)
    before = dump()

    refused = put(stack, rid, [row(first, interest_rate="13", commission_rate="6")])
    assert refused.status_code == 422
    assert refused.json()["errors"] == [
        {"loc": ["body", "rows", 0, "commission_rate"], "code": "rate_split_mismatch"}
    ]
    assert dump() == before

    ok = put(stack, rid, [row(first, interest_rate="13", commission_rate="5.00")])
    assert ok.status_code == 200, ok.text
    assert Decimal(ok.json()["records"][0]["commission_rate"]) == 5
    assert Decimal(ok.json()["records"][0]["interest_rate"]) == 13


def test_a_commission_rate_without_an_interest_rate_is_refused(stack):
    """The split is named by the interest rate; a lone commission rate has nothing to follow."""
    rid, first, _second = two_security_report(stack)
    before = dump()

    r = put(stack, rid, [{**row(first, period=10), "commission_rate": "6"}])

    assert r.status_code == 422
    assert dump() == before


def test_an_interest_rate_equal_to_the_current_one_changes_nothing(stack):
    rid, first, second = two_security_report(stack)
    before = dump()

    r = put(stack, rid, [row(first, interest_rate="12"), row(second, interest_rate="12.00")])

    assert r.status_code == 200 and r.json()["modified_at"] is None
    assert dump() == before


def test_a_rate_and_a_period_change_together_are_worked_out_together(stack):
    rid, first, _second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=10, unit="days", interest_rate="15")])

    one = r.json()["records"][0]
    assert Decimal(one["interest_amount"]) == interest("15", 10, 36000)
    assert Decimal(one["commission_amount"]) == interest("3", 10, 36000)
    assert (one["original_period"], one["original_unit"]) == (3, "months")  # Q70, unchanged


def test_a_rate_change_alone_keeps_no_period_original(stack):
    rid, first, _second = two_security_report(stack)

    one = put(stack, rid, [row(first, interest_rate="15")]).json()["records"][0]

    assert (one["original_period"], one["original_unit"], one["original_tds"]) == (None, None, None)


def test_a_rate_change_on_a_same_day_row_keeps_every_amount_zero(stack):
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, period=0)])

    one = put(stack, rid, [row(first, period=0, interest_rate="15")]).json()["records"][0]

    assert Decimal(one["interest_rate"]) == 15 and Decimal(one["commission_rate"]) == 3
    assert one["interest_amount"] == one["commission_amount"] == "0.00"


def test_a_stale_version_is_409_and_the_rate_is_not_saved(stack):
    rid, first, _second = two_security_report(stack)
    before = dump()

    r = put(stack, rid, [row(first, interest_rate="15")], version='"v99"')

    assert r.status_code == 409 and r.json()["code"] == "edit_conflict"
    assert dump() == before


def test_a_viewer_cannot_change_a_rate_and_a_decided_report_refuses_it(stack):
    rid, first, _second = two_security_report(stack)
    assert put(stack, rid, [row(first, interest_rate="15")], role=Role.VIEWER).status_code == 403
    assert act(stack, rid, "approve").status_code == 200

    r = put(stack, rid, [row(first, interest_rate="15")])

    assert r.status_code == 409 and r.json()["code"] == "not_pending"


def test_the_approval_uses_the_rows_own_split_and_the_security_is_not_changed_by_it(stack):
    """A row's split is report data: approving writes the row's dates, never its rates."""
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, interest_rate="15")])
    before_security = security(stack, first.reference_id)

    assert act(stack, rid, "approve").status_code == 200

    assert rates_of(stack, rid)[0] == (Decimal("15"), Decimal("3"))
    assert security(stack, first.reference_id).due_date != before_security.due_date


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: {**r, "extension_period": "3"},
        lambda r: {**r, "extension_period": 3.5},
        lambda r: {**r, "extension_period_unit": "weeks"},
        lambda r: {**r, "tds_flag": "yes"},
        lambda r: {**r, "tds_flag": 1},
        lambda r: {**r, "record_id": 0},
        lambda r: {k: v for k, v in r.items() if k != "tds_flag"},
        lambda r: {k: v for k, v in r.items() if k != "extension_period_unit"},
        lambda r: {**r, "note": "x"},
    ],
)
def test_a_malformed_row_is_422_and_nothing_is_saved(stack, mutate):
    rid, first, second = two_security_report(stack)
    before = dump()

    r = put(stack, rid, [row(first, period=10), mutate(row(second, period=5))])

    assert r.status_code == 422
    assert dump() == before


@pytest.mark.parametrize(
    "body",
    [{}, {"rows": []}, {"rows": "x"}, [], {"rows": [], "extra": 1}],
)
def test_an_empty_or_odd_body_is_422(stack, body):
    rid, _first, _second = two_security_report(stack)

    r = put(stack, rid, None, body=body)

    assert r.status_code == 422


def test_the_same_row_twice_is_422(stack):
    rid, first, _second = two_security_report(stack)

    r = put(stack, rid, [row(first, period=4), row(first, period=5)])

    assert r.status_code == 422


def test_a_row_that_is_not_in_this_report_is_422_and_the_other_rows_are_not_saved(stack):
    rid, first, _second = two_security_report(stack)
    add_securities(stack, REF_C)
    other = add_report(stack, refs=(REF_C,))
    (foreign,) = report(stack, other).records
    before = dump()

    r = put(stack, rid, [row(first, period=10), row(foreign, period=5)])
    missing = put(stack, rid, [row(first, period=10), {**row(first), "record_id": 999_999}])

    assert r.status_code == 422 and missing.status_code == 422
    assert dump() == before  # all or none: the valid row was not saved either


# ---- who may, and the order of the checks ----------------------------------------------


def test_a_viewer_gets_403_before_if_match_is_read(stack):
    rid, first, _second = two_security_report(stack)
    before = dump()

    no_header = put(stack, rid, [row(first, period=4)], role=Role.VIEWER, version=None)
    with_header = put(stack, rid, [row(first, period=4)], role=Role.VIEWER)
    bad_body = put(stack, rid, None, role=Role.VIEWER, version=None, body={"rows": []})

    assert no_header.status_code == with_header.status_code == bad_body.status_code == 403
    assert no_header.json()["code"] == "forbidden"
    assert dump() == before


def test_no_token_is_401(stack):
    rid, first, _second = two_security_report(stack)

    r = stack.client.put(
        f"/api/reports/{rid}/records", json={"rows": [row(first)]}, headers={"If-Match": '"v1"'}
    )

    assert r.status_code == 401


@pytest.mark.parametrize("header", ['W/"v1"', "v1", '"v1", "v2"', "*", '"vx"'])
def test_a_missing_or_malformed_if_match_is_428(stack, header):
    rid, first, _second = two_security_report(stack)
    before = dump()

    none = put(stack, rid, [row(first, period=4)], version=None)
    bad = put(stack, rid, [row(first, period=4)], version=header)

    assert none.status_code == 428 and bad.status_code == 428
    assert none.json()["code"] == "if_match_required"
    assert dump() == before


def test_a_stale_version_is_409_edit_conflict_with_the_current_version_only(stack):
    rid, first, _second = two_security_report(stack)
    assert put(stack, rid, [row(first, period=4)]).status_code == 200  # v1 -> v2
    before = dump()

    r = put(stack, rid, [row(first, period=5)], version='"v1"')

    assert r.status_code == 409
    assert r.json()["code"] == "edit_conflict" and r.json()["current_version"] == 2
    assert NAME not in r.text and str(AMOUNT) not in r.text
    assert dump() == before


def test_a_record_edit_after_the_read_makes_the_save_stale(stack):
    """W-C's single-row PATCH raises the report's version, so a Modify read before it is stale."""
    rid, first, second = two_security_report(stack)
    seen = etag(stack, rid)
    stack.client.patch(
        f"/api/reports/{rid}/records/{second.id}",
        json={"extension_period": 9},
        headers={**stack.auth(), "If-Match": '"v1"'},
    )

    r = put(stack, rid, [row(first, period=4)], version=seen)

    assert r.status_code == 409 and r.json()["code"] == "edit_conflict"


def test_a_decided_report_is_409_not_pending_and_keeps_its_rows(stack):
    rid, first, _second = two_security_report(stack)
    assert act(stack, rid, "approve").status_code == 200
    before = dump()

    r = put(stack, rid, [row(first, period=4)])  # the version he now sees

    assert r.status_code == 409 and r.json()["code"] == "not_pending"
    assert dump() == before


@pytest.mark.parametrize(
    "mode",
    [
        CalculationMode.DELETE,
        CalculationMode.UPDATE,
        CalculationMode.REPLACE,
        CalculationMode.PAIDOFF,  # Q102
    ],
)
def test_a_report_of_another_kind_is_409_mode_not_modifiable(stack, mode):
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A,), mode=mode)
    (only,) = report(stack, rid).records
    before = dump()

    r = put(stack, rid, [row(only, period=4)])

    assert r.status_code == 409 and r.json()["code"] == "mode_not_modifiable"
    assert dump() == before


def test_an_unknown_or_malformed_report_id_is_404_or_422(stack):
    missing = stack.client.put(
        "/api/reports/RPT_20260501_999/records",
        json={"rows": [{"record_id": 1, "extension_period": 1,
                        "extension_period_unit": "days", "tds_flag": False}]},
        headers={**stack.auth(), "If-Match": '"v1"'},
    )
    malformed = stack.client.put(
        "/api/reports/nope/records", json={"rows": []},
        headers={**stack.auth(), "If-Match": '"v1"'},
    )

    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    assert malformed.status_code == 422


# ---- all or nothing --------------------------------------------------------------------


def test_a_failure_halfway_through_the_batch_writes_nothing(stack, monkeypatch):
    rid, first, second = two_security_report(stack)
    before = dump()
    calls = []
    real = update_module.recalculate_record

    def boom(model, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError(f"{NAME} owes {AMOUNT} in {GROUP}")
        return real(model, **kw)

    monkeypatch.setattr(update_module, "recalculate_record", boom)

    r = put(stack, rid, [row(first, period=10, unit="days"), row(second, period=5)])

    assert r.status_code == 500 and len(calls) == 2
    assert NAME not in r.text and str(AMOUNT) not in r.text
    assert dump() == before  # the first row's change was rolled back with the rest


# ---- races (the claim, W-A's fix for W-C's edit) ---------------------------------------


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_save_that_loses_to_a_decision_is_409_and_changes_nothing(stack, monkeypatch, action):
    """The save is held before it takes the write lock; the decision commits; the save then
    finds the report at a new version. One winner, one 409."""
    rid, first, _second = two_security_report(stack)
    reached, decided = threading.Event(), threading.Event()
    real = update_module.lock_for_write

    def held(uow):
        if not decided.is_set() and not reached.is_set():
            reached.set()
            _wait_for(decided)
        return real(uow)

    monkeypatch.setattr(update_module, "lock_for_write", held)
    out: dict[str, object] = {}
    headers = {**stack.auth(), "If-Match": etag(stack, rid)}

    def save() -> None:
        out["response"] = stack.client.put(
            f"/api/reports/{rid}/records", json={"rows": [row(first, period=10)]},
            headers=headers,
        )

    thread = threading.Thread(target=save)
    thread.start()
    try:
        _wait_for(reached)
        decision = act(stack, rid, action)
        assert decision.status_code == 200
        after_decision = dump()
    finally:
        decided.set()
        thread.join(30)
    assert not thread.is_alive()

    saved = out["response"]
    assert saved.status_code == 409, saved.text
    assert saved.json()["code"] in ("edit_conflict", "not_pending")
    assert dump() == after_decision  # the save wrote no row, no report, no version
    assert report(stack, rid).records[0].original_period is None


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_decision_that_loses_to_a_save_is_409_and_approves_nothing(stack, monkeypatch, action):
    """The other way round: the decision is held at its claim, the save commits, the decision
    then finds the report changed. One winner, one 409; the securities stay as they were."""
    from finhive_app.infrastructure.database import versioning

    rid, first, _second = two_security_report(stack)
    reached, saved_event = threading.Event(), threading.Event()
    real = versioning.compare_and_swap

    def held(session, model, expected, apply):
        if not saved_event.is_set() and not reached.is_set():
            reached.set()
            _wait_for(saved_event)
        return real(session, model, expected, apply)

    monkeypatch.setattr(versioning, "compare_and_swap", held)
    out: dict[str, object] = {}
    seen = etag(stack, rid)
    securities_before = snapshot(stack)["securities"]

    def decide() -> None:
        out["response"] = stack.client.post(
            f"/api/approvals/{rid}/{action}", headers={**stack.auth(), "If-Match": seen}
        )

    thread = threading.Thread(target=decide)
    thread.start()
    try:
        _wait_for(reached)
        saving = put(stack, rid, [row(first, period=10, unit="days")], version=seen)
        assert saving.status_code == 200, saving.text
    finally:
        saved_event.set()
        thread.join(30)
    assert not thread.is_alive()

    decided = out["response"]
    assert decided.status_code == 409 and decided.json()["code"] == "edit_conflict"
    kept = report(stack, rid)
    assert kept.status is ReportStatus.PENDING
    assert kept.records[0].extension_period == 10  # the save won
    assert snapshot(stack)["securities"] == securities_before  # nothing was approved
    assert stored_report(stack, rid).decided_by is None


def test_the_claim_alone_refuses_a_rival_that_commits_after_the_read(stack, monkeypatch):
    """Without the write lock (a store that has none), a writer that gets in between the
    version check and the claim still makes the save fail whole: the claim is a
    compare-and-swap."""
    from finhive_app.infrastructure.database import versioning

    rid, first, _second = two_security_report(stack)
    seen = etag(stack, rid)
    monkeypatch.setattr(update_module, "lock_for_write", lambda uow: None)
    real = versioning.compare_and_swap

    def race(session, model, expected, apply):
        with stack.container.get_uow() as uow:  # another session commits first
            rival = uow.session.query(ReportModel).filter_by(report_id=rid).one()
            rival.updated_at = datetime(2026, 5, 2)
            uow.commit()
        return real(session, model, expected, apply)

    monkeypatch.setattr(versioning, "compare_and_swap", race)
    before_rows = [(r.extension_period, r.original_period) for r in report(stack, rid).records]

    r = put(stack, rid, [row(first, period=10)], version=seen)

    assert r.status_code == 409 and r.json()["code"] == "edit_conflict"
    assert r.json()["current_version"] == 2
    assert [
        (x.extension_period, x.original_period) for x in report(stack, rid).records
    ] == before_rows


# ---- the day formula changed: finished reports keep what they stored (Q187, Q189) -----------


def _make_legacy_daily(stack, rid, amounts) -> None:
    """Make the report look as if it was worked out before Q187: 1,000,000-style rows in days
    with the interest the old `/ 36500` formula stored (the stored amounts, written straight
    through the ORM like the loader of an old ledger)."""
    interest_old, commission_old = amounts
    with stack.container.get_uow() as uow:
        for rec in uow.session.query(ReportRecordModel).filter_by(report_id=rid).all():
            rec.extension_period = 30
            rec.extension_period_unit = ExtensionPeriodUnit.DAYS.value
            rec.interest_amount = interest_old
            rec.commission_amount = commission_old
            rec.tds_amount = Decimal("0.00")
            rec.chq_amount = interest_old
        uow.commit()


def _amounts(stack, rid) -> list[tuple[str, str, str, str]]:
    body = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()
    return [
        (r["interest_amount"], r["commission_amount"], r["tds_amount"], r["chq_amount"])
        for r in sorted(body["records"], key=lambda r: r["id"])
    ]


def test_an_approved_report_made_before_the_formula_change_keeps_its_stored_amounts(stack):
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A,), mode=CalculationMode.DAILY)
    old_interest, old_commission = Decimal("75494.67"), Decimal("37747.34")  # x 30 / 36500
    _make_legacy_daily(stack, rid, (old_interest, old_commission))
    assert act(stack, rid, "approve").status_code == 200

    stored = _amounts(stack, rid)

    assert stored == [("75494.67", "37747.34", "0.00", "75494.67")]
    new_interest = money(Decimal(AMOUNT) * 12 * 30 / 36000)
    assert new_interest == Decimal("76543.21") != old_interest  # the new formula would differ


def test_a_paid_off_report_made_before_the_formula_change_keeps_its_stored_amounts(stack):
    add_securities(stack, REF_A)
    rid = add_report(
        stack, refs=(REF_A,), mode=CalculationMode.PAIDOFF, status=ReportStatus.APPROVED
    )
    _make_legacy_daily(stack, rid, (Decimal("75494.67"), Decimal("37747.34")))

    assert _amounts(stack, rid) == [("75494.67", "37747.34", "0.00", "75494.67")]


def test_editing_a_pending_daily_report_uses_the_new_formula_and_leaves_an_approved_one(stack):
    add_securities(stack, REF_A, REF_B)
    approved = add_report(stack, refs=(REF_A,), mode=CalculationMode.DAILY)
    _make_legacy_daily(stack, approved, (Decimal("75494.67"), Decimal("37747.34")))
    assert act(stack, approved, "approve").status_code == 200
    pending = add_report(stack, refs=(REF_B,), mode=CalculationMode.DAILY)
    (rec,) = report(stack, pending).records

    r = put(stack, pending, [row(rec, period=30, unit="days")])

    assert r.status_code == 200, r.text
    one = r.json()["records"][0]
    assert Decimal(one["interest_amount"]) == money(Decimal(AMOUNT) * 12 * 30 / 36000)
    assert Decimal(one["interest_amount"]) == Decimal("76543.21")
    assert Decimal(one["commission_amount"]) == Decimal("38271.61")
    assert _amounts(stack, approved) == [("75494.67", "37747.34", "0.00", "75494.67")]  # Q189


# ---- approval of a same-day row (Q68, Q79) ---------------------------------------------


def test_approving_a_report_with_a_same_day_row_leaves_that_security_alone(stack):
    """The 0-day approval proof: one row is made Same day through the API, the other stays 3
    months. Approval moves the dates of the second security only; the first keeps its dates and
    its status."""
    rid, first, second = two_security_report(stack)
    before = {ref: security(stack, ref) for ref in (REF_A, REF_B)}
    assert put(stack, rid, [row(first, period=0)]).status_code == 200

    approved = act(stack, rid, "approve")

    assert approved.status_code == 200
    same_day, extended = security(stack, REF_A), security(stack, REF_B)
    assert (same_day.giving_date, same_day.due_date, same_day.status) == (
        before[REF_A].giving_date,
        before[REF_A].due_date,
        before[REF_A].status,
    )
    assert same_day.status is SecurityStatus.OVERDUE
    assert (extended.giving_date, extended.due_date) == (date(2026, 4, 1), date(2026, 7, 1))


def test_a_same_day_row_whose_new_dates_are_its_due_date_still_leaves_the_security_alone(stack):
    """What the desktop's cell edit made of a typed 0 before this lane (new giving date = old
    due date): the security was moved and went Overdue. The rule is on the record, not on its
    dates."""
    add_securities(stack, REF_A, giving=date(2026, 5, 1), due=date(2026, 9, 1),
              status=SecurityStatus.ACTIVE)
    rid = add_report(stack, refs=(REF_A,))
    with stack.container.get_uow() as uow:
        model = uow.session.query(ReportRecordModel).filter_by(report_id=rid).one()
        model.extension_period = 0
        model.post_extension_giving_date = date(2026, 9, 1)
        model.post_extension_due_date = date(2026, 9, 1)
        uow.commit()

    assert act(stack, rid, "approve").status_code == 200

    kept = security(stack, REF_A)
    assert (kept.giving_date, kept.due_date, kept.status) == (
        date(2026, 5, 1),
        date(2026, 9, 1),
        SecurityStatus.ACTIVE,
    )


def test_reverting_a_report_with_a_same_day_row_restores_the_other_security_only(stack):
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, period=0)])
    assert act(stack, rid, "approve").status_code == 200
    # the same-day security is edited later: a revert must not call that a conflict, or undo it
    stack.client.patch(
        f"/api/securities/{REF_A}", json={"amount": 5},
        headers={**stack.auth(), "If-Match": '"v1"'},
    )

    reverted = act(stack, rid, "revert")

    assert reverted.status_code == 200, reverted.text
    assert security(stack, REF_A).due_date == date(2026, 4, 1)
    assert int(security(stack, REF_A).amount) == 5
    assert security(stack, REF_B).due_date == date(2026, 4, 1)


def test_the_desktops_approval_follows_the_same_rule(stack):
    """The desktop approves through `ApproveReport` itself, not over HTTP."""
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, period=0)])
    use_case = ApproveReport(
        stack.container.get_uow,
        stack.container.recovery_service,
        stack.container.backup_service,
        stack.container.event_bus,
        clock=stack.container.clock,
    )

    assert use_case.execute(rid).success is True

    assert security(stack, REF_A).due_date == date(2026, 4, 1)
    assert security(stack, REF_B).due_date == date(2026, 7, 1)


def test_a_paid_off_row_is_archived_on_approval_whatever_its_period(stack):
    """The same-day rule is for Monthly, Daily and Both. A Paid-off report archives the security on
    its paid-off date (a paid-off on the due date has period 0 today)."""
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A,), mode=CalculationMode.PAIDOFF)
    with stack.container.get_uow() as uow:
        model = uow.session.query(ReportRecordModel).filter_by(report_id=rid).one()
        model.extension_period = 0
        model.paidoff_date = date(2026, 4, 1)
        uow.commit()

    assert act(stack, rid, "approve").status_code == 200

    assert security(stack, REF_A).is_active is False


# ---- who decided (W-A N5, Q98) ---------------------------------------------------------


def test_approve_reject_and_revert_record_who_decided_and_the_role(stack):
    add_securities(stack, REF_A, REF_B)
    approved = add_report(stack, refs=(REF_A,))
    rejected = add_report(stack, refs=(REF_B,))
    owner = me(stack)

    assert act(stack, approved, "approve").status_code == 200
    assert act(stack, rejected, "reject").status_code == 200
    reads = {
        rid: stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()
        for rid in (approved, rejected)
    }

    assert all(r["decided_by_role"] == "owner" for r in reads.values())
    assert all("decided_by" not in r and "modified_by" not in r for r in reads.values())
    assert all(r["modified_by_role"] is None and r["modified_at"] is None for r in reads.values())
    assert {stored_report(stack, rid).decided_by for rid in reads} == {owner}  # the ledger's id
    assert act(stack, approved, "revert").status_code == 200
    again = stack.client.get(f"/api/approvals/{approved}", headers=stack.auth()).json()
    assert again["status"] == "reverted" and again["decided_by_role"] == "owner"
    assert stored_report(stack, approved).decided_by == owner


def test_a_refused_action_leaves_decided_by_empty(stack):
    add_securities(stack, REF_A)
    first = add_report(stack, refs=(REF_A,))
    second = add_report(stack, refs=(REF_A,))  # shares the security: approval needs force

    refused = act(stack, first, "approve")
    not_approved = act(stack, first, "revert")

    assert refused.status_code == 409 and not_approved.status_code == 409
    assert stored_report(stack, first).decided_by is None
    assert stored_report(stack, second).decided_by is None


def test_a_person_with_no_membership_left_has_no_role(stack):
    """`modified_by_role` is looked up from `memberships`; a deactivated person has none."""
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, period=4)], role=Role.BOOKKEEPER)
    uid = me(stack, Role.BOOKKEEPER)
    session = DatabaseSession.get_session()
    try:
        session.query(MembershipModel).filter_by(user_id=uid).update({"active": False})
        session.commit()
    finally:
        session.close()

    read = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()

    assert read["modified_by_role"] is None and read["modified_at"] is not None
    assert stored_report(stack, rid).modified_by == uid  # the ledger still knows who


# ---- the shared edit, as the desktop uses it -------------------------------------------


def test_the_desktops_cell_edit_keeps_the_first_values_and_its_dates_for_period_0_as_before(stack):
    """The desktop's cell edit is not the API: it keeps what it showed for a typed 0 (new giving
    date = the old due date) until the desktop lane decides. Only the originals are new, and
    the desktop does not show them."""
    rid, first, _second = two_security_report(stack)

    updated = UpdateReportRecord(stack.container.get_uow).execute(
        rid, first.id, ReportRecordUpdateDTO(extension_period=0)
    )

    assert updated.interest_amount == Decimal("0.00")
    assert (updated.post_extension_giving_date, updated.post_extension_due_date) == (
        date(2026, 4, 1),
        date(2026, 4, 1),
    )
    assert (updated.original_period, updated.original_unit) == (3, ExtensionPeriodUnit.MONTHS)


def test_a_rate_edit_alone_keeps_no_original(stack):
    rid, first, _second = two_security_report(stack)

    updated = UpdateReportRecord(stack.container.get_uow).execute(
        rid, first.id, ReportRecordUpdateDTO(interest_rate=Decimal("10"))
    )

    assert updated.original_period is None and updated.original_tds is None


def _fake_record(**over):
    fields = dict(
        amount=1_000_000, interest_rate=Decimal("12"), commission_rate=Decimal("6"),
        extension_period=3, extension_period_unit="months", tds_flag=True,
        giving_date=date(2026, 1, 1), due_date=date(2026, 8, 1),
        interest_amount=None, commission_amount=None, tds_amount=None, chq_amount=None,
        post_extension_giving_date=None, post_extension_due_date=None,
    )
    fields.update(over)
    return SimpleNamespace(**fields)


def test_recalculate_record_months_days_and_same_day():
    months = _fake_record()
    recalculate_record(months)
    assert (months.interest_amount, months.commission_amount) == (
        Decimal("30000.00"), Decimal("15000.00"))
    assert (months.tds_amount, months.chq_amount) == (Decimal("3000.00"), Decimal("27000.00"))
    assert months.post_extension_due_date == date(2026, 11, 1)

    days = _fake_record(extension_period=10, extension_period_unit="days", tds_flag=False)
    recalculate_record(days)
    assert days.interest_amount == Decimal("3333.33")  # 1,000,000 x 12 x 10 / 36000 (Q187)
    assert days.post_extension_due_date == date(2026, 8, 11)

    same_day = _fake_record(extension_period=0, extension_period_unit="days")
    recalculate_record(same_day)
    assert [same_day.interest_amount, same_day.commission_amount, same_day.tds_amount,
            same_day.chq_amount] == [Decimal("0.00")] * 4
    assert (same_day.post_extension_giving_date, same_day.post_extension_due_date) == (
        date(2026, 1, 1), date(2026, 8, 1))


# ---- one security through a report (Q74) ---------------------------------------------------


def test_one_security_goes_through_a_report_and_answers_202(stack):
    add_securities(stack, REF_A)
    before = snapshot(stack)["securities"]

    r = stack.client.post(
        "/api/securities/extend",
        json={"reference_ids": [REF_A], "extension_period": 2, "interest_rate": "12",
              "tds_flag": True},
        headers=stack.auth(),
    )

    assert r.status_code == 202
    rid = r.json()["report_id"]
    assert r.json() == {"report_id": rid, "status": "pending"}
    (rec,) = report(stack, rid).records
    assert str(rec.interest_amount) == str(interest("12", 2, 1200))
    assert rec.post_extension_due_date == date(2026, 6, 1)
    assert snapshot(stack)["securities"] == before  # nothing is extended until approval


# ---- no name, group or amount in a log, a body or a metric (rule 9) --------------------


def test_the_raw_log_holds_nothing_from_any_outcome_of_the_modify_route(stack, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    bodies: list[str] = []

    def keep(response):
        if response.status_code >= 400:  # a 2xx body is the report itself, names included
            bodies.append(response.text)
        return response

    rid, first, second = two_security_report(stack)
    add_securities(stack, REF_C)
    other = add_report(stack, refs=(REF_C,), mode=CalculationMode.DELETE)
    (foreign,) = report(stack, other).records
    keep(put(stack, rid, [row(first, period=4)], role=Role.VIEWER))  # 403
    keep(put(stack, rid, [row(first, period=4)], version=None))  # 428
    keep(put(stack, rid, [row(first, period=4)], version='"v99"'))  # 409 stale
    keep(put(stack, rid, [row(first, interest_rate="99")]))  # 422 rate out of range
    keep(put(stack, rid, [row(foreign, period=3)]))  # 422 foreign row
    keep(put(stack, other, [row(foreign, period=3)]))  # 409 mode
    keep(put(stack, rid, [row(first, period=0), row(second, period=10, unit="days", tds=True)]))
    keep(put(stack, rid, [row(first, period=4)], version='"v1"'))  # 409 stale after a save
    keep(act(stack, rid, "approve"))
    keep(put(stack, rid, [row(first, period=4)]))  # 409 not pending

    def boom(model, **kw):
        raise RuntimeError(f"{NAME} owes {AMOUNT} in {GROUP} to {DEPOSITOR}")

    rid2, a, _b = two_security_report_again(stack)
    with monkeypatch.context() as patched:
        patched.setattr(update_module, "recalculate_record", boom)
        assert keep(put(stack, rid2, [row(a, period=4)])).status_code == 500

    secrets_ = (NAME, DEPOSITOR, GROUP, str(AMOUNT), "7,654,321", "76,54,321")
    log_file = config.LOG_FILE.read_text() if config.LOG_FILE.exists() else ""
    assert len(caplog.records) > 0 and len(bodies) >= 8  # the scan is not vacuous
    for secret in secrets_:
        assert secret not in caplog.text, ("log records", secret)
        assert secret not in log_file, ("log file", secret)
        for body in bodies:
            assert secret not in body, ("response body", secret)
    for body in bodies:  # no email in any body either
        assert "@finhive.local" not in body


def test_no_response_of_a_new_or_changed_route_carries_an_email(stack):
    """Q98: the web shows "Modified by bookkeeper, 06 Dec 10:42". The database keeps user ids;
    the API says the role and the time, never an email, a name or a user id. Every outcome of
    the Modify save, the approval read, the three actions, the row patch and the extend, for
    every role: the body, the headers and every key are scanned."""
    import re

    email_shape = re.compile(r"[^\s\"@]+@[^\s\"@]+\.[a-z]{2,}", re.IGNORECASE)
    seen: list = []

    def keep(response):
        seen.append(response)
        return response

    rid, first, second = two_security_report(stack)
    add_securities(stack, REF_C, REF_D)
    other = add_report(stack, refs=(REF_C,))
    third = add_report(stack, refs=(REF_D,))
    keep(put(stack, rid, [row(first, period=4)], role=Role.BOOKKEEPER))  # 200
    keep(put(stack, rid, [row(second, period=0)], role=Role.BOOKKEEPER))  # 200
    keep(put(stack, rid, [row(first, period=4)], role=Role.VIEWER))  # 403
    keep(put(stack, rid, [row(first, period=5)], version=None))  # 428
    keep(put(stack, rid, [row(first, period=5)], version='"v1"'))  # 409
    keep(put(stack, rid, [row(first, interest_rate="99")]))  # 422
    for role in Role:
        keep(stack.client.get(f"/api/approvals/{rid}", headers=stack.auth(role)))
        keep(stack.client.get("/api/approvals", headers=stack.auth(role)))
        keep(stack.client.get(f"/api/reports/{rid}", headers=stack.auth(role)))
        keep(stack.client.get(f"/api/reports/{rid}/records", headers=stack.auth(role)))
    keep(stack.client.patch(
        f"/api/reports/{rid}/records/{first.id}", json={"extension_period": 0},
        headers={**stack.auth(Role.BOOKKEEPER), "If-Match": etag_of_record(stack, rid, first)},
    ))
    keep(stack.client.post(
        "/api/securities/extend",
        json={"reference_ids": [REF_D], "extension_period": 2, "interest_rate": "12"},
        headers=stack.auth(Role.BOOKKEEPER),
    ))
    keep(act(stack, rid, "approve", role=Role.OWNER))
    keep(act(stack, rid, "revert", role=Role.OWNER))
    keep(act(stack, other, "reject", role=Role.OWNER))
    keep(act(stack, third, "approve", role=Role.OWNER, version='"v9"'))  # 409
    keep(stack.client.get(f"/api/approvals/{rid}", headers=stack.auth(Role.BOOKKEEPER)))
    keep(stack.client.get(f"/api/approvals/{other}", headers=stack.auth(Role.BOOKKEEPER)))

    def keys(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                yield key
                yield from keys(inner)
        elif isinstance(value, list):
            for inner in value:
                yield from keys(inner)

    assert len(seen) >= 25 and {r.status_code for r in seen} >= {200, 202, 403, 409, 422, 428}
    decided_reads = [
        r.json() for r in seen
        if r.request.url.path == f"/api/approvals/{rid}" and r.status_code == 200
    ]
    assert any(body["decided_by_role"] == "owner" for body in decided_reads)  # not vacuous
    assert any(body["modified_by_role"] == "bookkeeper" for body in decided_reads)
    user_ids = {me(stack, role) for role in Role}
    for response in seen:
        text = response.text + repr(dict(response.headers))
        assert not email_shape.search(text), (response.request.url.path, response.status_code)
        assert not any(uid in text for uid in user_ids), (response.request.url.path, "user id")
        for email in EMAILS.values():
            assert email not in text and email.split("@")[0] + "@" not in text
        if response.headers.get("content-type", "").split(";")[0].endswith("json"):
            assert not [k for k in keys(response.json()) if "email" in str(k).lower()]
            assert not {"modified_by", "decided_by"} & set(keys(response.json()))


def etag_of_record(stack, rid, record) -> str:
    listed = stack.client.get(f"/api/reports/{rid}/records", headers=stack.auth()).json()["items"]
    (mine,) = [x for x in listed if x["id"] == record.id]
    return f'"v{mine["row_version"]}"'


def patch_row(stack, rid, record, body, role=Role.BOOKKEEPER):
    return stack.client.patch(
        f"/api/reports/{rid}/records/{record.id}",
        json=body,
        headers={**stack.auth(role), "If-Match": etag_of_record(stack, rid, record)},
    )


def two_security_report_again(stack):
    add_securities(stack, "2026_07_001", "2026_07_002")
    rid = add_report(stack, refs=("2026_07_001", "2026_07_002"))
    first, second = sorted(report(stack, rid).records, key=lambda r: r.id)
    return rid, first, second


def test_the_new_columns_hold_no_name_or_amount_in_clear(stack):
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, period=10, unit="days", tds=True)])

    raw = repr(dump()) + repr(ledger_rows(DatabaseSession.get_engine()))

    for secret in (NAME, DEPOSITOR, GROUP, str(AMOUNT)):
        assert secret not in raw


# ---- fix cycle (Opus review of 9247526; Q100 to Q103) ----------------------------------


def set_records(stack, rid, **values) -> None:
    with stack.container.get_uow() as uow:
        for model in uow.session.query(ReportRecordModel).filter_by(report_id=rid):
            for field, value in values.items():
                setattr(model, field, value)
        uow.commit()


def test_the_save_answers_with_the_conflicts_and_the_etag_the_approval_read_gives(stack):
    """S1: the save's answer is the report as the approval read gives it, so the "shares a security
    with another pending report" warning does not vanish after a save."""
    rid, first, _second = two_security_report(stack)
    add_report(stack, refs=(REF_A,))  # another pending report on the same security
    before = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth())

    saved = put(stack, rid, [row(first, period=5)])
    after = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth())

    assert before.json()["conflict_ref_ids"] == [REF_A]
    assert saved.json()["conflict_ref_ids"] == [REF_A] == after.json()["conflict_ref_ids"]
    assert saved.headers["etag"] == after.headers["etag"] != before.headers["etag"]


def test_undo_restores_a_same_day_row_that_an_older_approval_moved(stack, monkeypatch):
    """S2: before the same-day rule the desktop could type 0, and approval moved that security (new
    giving date = due date = its old due date). Undo of such a report still restores it."""
    add_securities(stack, REF_A, giving=date(2026, 5, 1), due=date(2026, 9, 1),
              status=SecurityStatus.ACTIVE)
    rid = add_report(stack, refs=(REF_A,))
    set_records(stack, rid, extension_period=0,
                giving_date=date(2026, 5, 1), due_date=date(2026, 9, 1),
                post_extension_giving_date=date(2026, 9, 1),
                post_extension_due_date=date(2026, 9, 1))
    with monkeypatch.context() as older:  # approval as it was before this lane
        older.setattr(approve_module, "writes_security_dates", lambda rec: bool(
            rec.post_extension_giving_date and rec.post_extension_due_date))
        approving = ApproveReport(stack.container.get_uow, stack.container.recovery_service,
                                  stack.container.backup_service, stack.container.event_bus,
                                  clock=stack.container.clock)
        assert approving.execute(rid).success
    moved = security(stack, REF_A)
    assert (moved.giving_date, moved.due_date) == (date(2026, 9, 1), date(2026, 9, 1))

    result = UndoApprovedReport(stack.container.get_uow, stack.container.event_bus,
                                clock=stack.container.clock).execute(rid)

    assert result.success is True
    after = security(stack, REF_A)
    assert (after.giving_date, after.due_date) == (date(2026, 5, 1), date(2026, 9, 1))


def test_undo_of_a_desktop_typed_zero_that_is_approved_now_leaves_the_security_and_is_not_refused(
    stack,
):
    """S5 (M16): the other half of the same-day rule. The desktop's typed 0 keeps new dates
    (due, due); approval leaves the security at its own dates; the revert must neither refuse that as
    `changed_since_approval` nor move the security."""
    rid, first, second = two_security_report(stack)
    UpdateReportRecord(stack.container.get_uow).execute(
        rid, first.id, ReportRecordUpdateDTO(extension_period=0)
    )
    assert act(stack, rid, "approve").status_code == 200
    kept = security(stack, REF_A)
    assert (kept.giving_date, kept.due_date) == (date(2026, 1, 1), date(2026, 4, 1))

    reverted = act(stack, rid, "revert")

    assert reverted.status_code == 200, reverted.text
    still = security(stack, REF_A)
    assert (still.giving_date, still.due_date) == (date(2026, 1, 1), date(2026, 4, 1))
    assert security(stack, REF_B).due_date == date(2026, 4, 1)  # the other row was restored


def test_a_revert_records_the_reverter_even_when_someone_else_decided_before(stack):
    """S5 (M6): the old test approved and reverted as the same owner, so `decided_by` held that
    id already. Here another person holds it when the owner reverts."""
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A,))
    assert act(stack, rid, "approve").status_code == 200
    someone_else = me(stack, Role.BOOKKEEPER)
    with stack.container.get_uow() as uow:
        uow.session.query(ReportModel).filter_by(report_id=rid).update(
            {"decided_by": someone_else}
        )
        uow.commit()
    assert stored_report(stack, rid).decided_by == someone_else

    assert act(stack, rid, "revert").status_code == 200

    assert stored_report(stack, rid).decided_by == me(stack)


def test_a_modify_marks_a_tracked_agent_proposal_owner_edited(stack):
    """S5 (M24, D-19 item 21)."""
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A,), actor=ReportActor.AGENT)
    with stack.container.get_uow() as uow:
        uow.session.query(ReportModel).filter_by(report_id=rid).update({"owner_edited": False})
        uow.commit()
    (rec,) = report(stack, rid).records
    assert stored_report(stack, rid).owner_edited is False

    assert put(stack, rid, [row(rec, period=5)]).status_code == 200

    assert stored_report(stack, rid).owner_edited is True


# ---- Q102: a Paid-off report cannot be modified ----------------------------------------


def paid_off_report(stack):
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A,), mode=CalculationMode.PAIDOFF)
    (rec,) = report(stack, rid).records
    return rid, rec


def test_a_paid_off_report_is_409_on_the_modify_save(stack):
    rid, rec = paid_off_report(stack)
    before = dump()

    r = put(stack, rid, [row(rec, tds=True)])

    assert r.status_code == 409 and r.json()["code"] == "mode_not_modifiable"
    assert dump() == before


def test_a_paid_off_report_is_409_on_the_api_row_patch(stack):
    rid, rec = paid_off_report(stack)
    before = dump()

    r = patch_row(stack, rid, rec, {"tds_flag": True})

    assert r.status_code == 409 and r.json()["code"] == "mode_not_modifiable"
    assert NAME not in r.text and str(AMOUNT) not in r.text
    assert dump() == before


def test_the_desktops_cell_edit_still_edits_a_paid_off_report(stack):
    """Q102 binds the API only: the desktop's own cell edit does not change."""
    rid, rec = paid_off_report(stack)

    updated = UpdateReportRecord(stack.container.get_uow).execute(
        rid, rec.id, ReportRecordUpdateDTO(tds_flag=True)
    )

    assert updated.tds_flag is True


# ---- S4 and Q103: the row PATCH is a Modify too -----------------------------------------


def test_the_row_patch_records_who_modified_and_when_and_relabels_the_report(stack):
    rid, first, _second = two_security_report(stack)

    patched = patch_row(
        stack, rid, first, {"extension_period": 10, "extension_period_unit": "days"}
    )
    read = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()

    assert patched.status_code == 200 and patched.json()["original_period"] == 3
    assert read["modified_by_role"] == "bookkeeper" and read["modified_at"] is not None
    assert "modified_by" not in read
    assert read["mode"] == "Both"
    assert stored_report(stack, rid).modified_by == me(stack, Role.BOOKKEEPER)

    back = patch_row(stack, rid, first, {"extension_period_unit": "months"})
    assert back.status_code == 200
    read = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()
    assert read["mode"] == "Monthly"


def test_a_row_patch_that_changes_nothing_does_not_mark_the_report_modified(stack):
    rid, first, _second = two_security_report(stack)

    r = patch_row(stack, rid, first, {"extension_period": first.extension_period})

    assert r.status_code == 200
    read = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()
    assert read["modified_by_role"] is None and read["modified_at"] is None


def test_the_desktops_cell_edit_marks_nothing_and_keeps_the_label(stack):
    rid, first, _second = two_security_report(stack)

    UpdateReportRecord(stack.container.get_uow).execute(
        rid, first.id, ReportRecordUpdateDTO(extension_period_unit=ExtensionPeriodUnit.DAYS)
    )

    stored = stored_report(stack, rid)
    assert stored.modified_by is None and stored.modified_at is None
    assert stored.report_mode == CalculationMode.MONTHLY.value  # no principal, no relabel


def test_modified_at_follows_the_containers_clock_on_the_save_and_on_the_patch(stack):
    """N1: the day comes from the container's clock (the stack pins 2026-06-01)."""
    rid, first, second = two_security_report(stack)

    put(stack, rid, [row(first, period=4)])
    saved_on = stored_report(stack, rid).modified_at
    patch_row(stack, rid, second, {"extension_period": 4})
    patched_on = stored_report(stack, rid).modified_at

    assert saved_on.date() == date(2026, 6, 1) == patched_on.date()


# ---- N3: a row may keep the period it has, even outside 0 to 999 -----------------------


def test_a_row_keeps_a_period_outside_0_to_999_when_it_is_sent_back_and_cannot_change_to_one(stack):
    add_securities(stack, REF_A)
    made = stack.client.post(
        "/api/securities/extend",
        json={"reference_ids": [REF_A], "extension_period": 1200,
              "extension_period_unit": "days", "interest_rate": "12"},
        headers=stack.auth(),
    )
    assert made.status_code == 202
    rid = made.json()["report_id"]
    (rec,) = report(stack, rid).records

    toggled = put(stack, rid, [row(rec, tds=True)])
    before = dump()
    refused = put(stack, rid, [row(rec, period=1000, tds=True)])
    after_refused = dump()
    lowered = put(stack, rid, [row(rec, period=999, tds=True)])

    assert toggled.status_code == 200 and toggled.json()["records"][0]["extension_period"] == 1200
    assert Decimal(toggled.json()["records"][0]["tds_amount"]) > 0
    assert refused.status_code == 422 and refused.json()["code"] == "validation_failed"
    assert refused.json()["errors"] == [
        {"loc": ["body", "rows", 0, "extension_period"], "code": "period_out_of_range"}
    ]
    assert after_refused == before  # a refused save writes nothing
    assert lowered.status_code == 200 and lowered.json()["records"][0]["extension_period"] == 999


# ---- N4: a date that leaves the calendar is a 422, not a 500 ---------------------------


def test_a_period_that_takes_a_date_out_of_the_calendar_is_422_on_both_routes(stack):
    rid, first, second = two_security_report(stack)
    set_records(stack, rid, due_date=date(9999, 6, 1))
    before = dump()

    saved = put(stack, rid, [row(first, period=999, unit="months")])
    patched = patch_row(stack, rid, second, {"extension_period": 999})

    assert saved.status_code == 422 and patched.status_code == 422
    assert saved.json()["errors"] == [{"loc": ["body", "rows"], "code": "date_out_of_range"}]
    assert patched.json()["errors"] == [
        {"loc": ["body", "extension_period"], "code": "date_out_of_range"}
    ]
    assert NAME not in saved.text and NAME not in patched.text
    assert dump() == before  # nothing half written


# ---- review S1 and N5: the row PATCH keeps the one-total rule too ----------------------


def test_the_row_patch_refuses_a_commission_rate_on_its_own(stack):
    rid, first, _second = two_security_report(stack)
    before = dump()

    r = patch_row(stack, rid, first, {"commission_rate": "50"})
    both = patch_row(stack, rid, first, {"interest_rate": "10", "commission_rate": "8"})

    assert r.status_code == 422 and both.status_code == 422
    assert r.json()["code"] == "validation_failed"
    assert dump() == before  # the total of every row is still 18
    assert rates_of(stack, rid) == [(Decimal("12.00"), Decimal("6.00"))] * 2


def test_the_row_patch_moves_the_split_and_keeps_the_total(stack):
    rid, first, second = two_security_report(stack)

    r = patch_row(stack, rid, first, {"interest_rate": "11.99"})

    assert r.status_code == 200
    body = r.json()
    assert (Decimal(body["interest_rate"]), Decimal(body["commission_rate"])) == (
        Decimal("11.99"),
        Decimal("6.01"),
    )
    assert rates_of(stack, rid) == [
        (Decimal("11.99"), Decimal("6.01")),
        (Decimal("12.00"), Decimal("6.00")),
    ]
    assert Decimal(body["interest_amount"]) == interest("11.99", 3, 1200)
    assert Decimal(body["commission_amount"]) == interest("6.01", 3, 1200)


@pytest.mark.parametrize("bad", ["18.01", "100", "150"])
def test_the_row_patch_refuses_an_interest_rate_above_the_total(stack, bad):
    rid, first, _second = two_security_report(stack)
    before = dump()

    r = patch_row(stack, rid, first, {"interest_rate": bad})

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert r.json()["errors"] == [{"loc": ["body", "interest_rate"], "code": "rate_out_of_range"}]
    assert dump() == before


def test_the_row_patch_never_rounds_a_four_decimal_rate_away(stack):
    rid, first, _second = two_security_report(stack)
    before = dump()

    r = patch_row(stack, rid, first, {"interest_rate": "1.2345"})

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert dump() == before


def test_an_interest_rate_above_100_on_a_total_above_100_is_rate_out_of_range(stack):
    """N5: a report made from two rates of up to 100 each may total up to 200."""
    rid, first, second = two_security_report(stack)
    set_records(stack, rid, interest_rate=Decimal("100"), commission_rate=Decimal("80"))
    before = dump()

    over = put(stack, rid, [row(first, interest_rate="180.01")])
    patched = patch_row(stack, rid, second, {"interest_rate": "180.01"})
    inside = put(stack, rid, [row(first, interest_rate="150")])

    for refused, loc in (
        (over, ["body", "rows", 0, "interest_rate"]),
        (patched, ["body", "interest_rate"]),
    ):
        assert refused.status_code == 422
        assert refused.json()["errors"] == [{"loc": loc, "code": "rate_out_of_range"}]
    assert dump() != before  # only the valid save below wrote anything
    assert inside.status_code == 200
    assert rates_of(stack, rid)[0] == (Decimal("150.00"), Decimal("30.00"))


def test_a_stale_row_patch_is_409_before_a_bad_rate_is_looked_at(stack):
    rid, first, _second = two_security_report(stack)
    assert patch_row(stack, rid, first, {"interest_rate": "10"}).status_code == 200
    before = dump()

    r = stack.client.patch(
        f"/api/reports/{rid}/records/{first.id}",
        json={"interest_rate": "20"},  # above the total, and the version it names is old
        headers={**stack.auth(Role.BOOKKEEPER), "If-Match": '"v1"'},
    )

    assert r.status_code == 409 and r.json()["code"] == "edit_conflict"
    assert dump() == before
