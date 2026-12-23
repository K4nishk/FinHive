"""Wave 4 stack step, Q131: a report row keeps the rate pair it was made with.

Migration 0012 stores `original_interest_rate` and `original_commission_rate` on every report row.
They are set when the row is written (the same pair as its rates) and never change, so after a
rate edit in Modify (Q113) the web can show old -> new, as it does for Period (Q70). Through the
real Container and the real use cases on a throwaway ledger, like the Modify tests.
"""

from __future__ import annotations

from decimal import Decimal

from loan_manager.application.dtos.report_dto import ReportRecordUpdateDTO
from loan_manager.application.use_cases.reports.get_reports import UpdateReportRecord
from loan_manager.infrastructure.database.models import ReportRecordModel

from . import test_api_approval_actions as base
from .test_api_modify_report import put, row, two_security_report

stack = base.stack  # the fixture of the approval tests: same ledger, same three sign-ins


def _originals(record: dict) -> tuple:
    return (record.get("original_interest_rate"), record.get("original_commission_rate"))


def _stored_originals(stack, rid) -> list[tuple]:
    with stack.container.get_uow() as uow:
        rows = (
            uow.session.query(ReportRecordModel)
            .filter_by(report_id=rid)
            .order_by(ReportRecordModel.id)
            .all()
        )
        return [(r.original_interest_rate, r.original_commission_rate) for r in rows]


def _detail(stack, rid) -> list[dict]:
    body = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()
    return sorted(body["records"], key=lambda r: r["id"])


def test_a_new_report_row_keeps_the_rate_pair_it_was_made_with_as_its_original(stack):
    rid, _first, _second = two_security_report(stack)

    one, two = _detail(stack, rid)

    assert _originals(one) == ("12.00", "6.00")
    assert _originals(two) == ("12.00", "6.00")
    assert _stored_originals(stack, rid) == [(Decimal("12.00"), Decimal("6.00"))] * 2


def test_a_rate_change_in_modify_keeps_the_original_pair_next_to_the_new_split(stack):
    rid, first, _second = two_security_report(stack)

    saved = put(stack, rid, [row(first, interest_rate="13.5")])

    assert saved.status_code == 200, saved.text
    one, two = sorted(saved.json()["records"], key=lambda r: r["id"])
    assert (Decimal(one["interest_rate"]), Decimal(one["commission_rate"])) == (
        Decimal("13.5"),
        Decimal("4.5"),
    )
    assert _originals(one) == ("12.00", "6.00")  # old -> new: 12 + 6 -> 13.5 + 4.5
    assert _originals(two) == ("12.00", "6.00")  # untouched: original = current
    assert [_originals(r) for r in _detail(stack, rid)] == [("12.00", "6.00")] * 2


def test_a_second_rate_change_never_replaces_the_original_pair(stack):
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, interest_rate="13.5")])

    again = put(stack, rid, [row(first, interest_rate="9")]).json()["records"]
    one = min(again, key=lambda r: r["id"])

    assert Decimal(one["interest_rate"]) == Decimal("9")
    assert _originals(one) == ("12.00", "6.00")


def test_a_rate_put_back_to_the_original_shows_original_equal_to_current(stack):
    rid, first, _second = two_security_report(stack)
    put(stack, rid, [row(first, interest_rate="13.5")])

    records = put(stack, rid, [row(first, interest_rate="12")]).json()["records"]
    back = min(records, key=lambda r: r["id"])

    assert (back["interest_rate"], back["commission_rate"]) == _originals(back) == ("12.00", "6.00")


def test_a_period_change_leaves_the_original_rates_equal_to_the_current_ones(stack):
    rid, first, _second = two_security_report(stack)

    records = put(stack, rid, [row(first, period=10, unit="days")]).json()["records"]
    one = min(records, key=lambda r: r["id"])

    assert (one["interest_rate"], one["commission_rate"]) == _originals(one) == ("12.00", "6.00")


def test_the_desktop_record_edit_changes_the_rates_and_never_the_originals(stack):
    """The desktop grid saves Rate % or Comm % on its own (Q132, unchanged). The originals stay
    what the row was made with; the desktop shows none of them."""
    rid, first, _second = two_security_report(stack)

    updated = UpdateReportRecord(stack.container.get_uow).execute(
        rid, first.id, ReportRecordUpdateDTO(commission_rate=Decimal("2"))
    )

    assert updated.commission_rate == Decimal("2")
    assert (
        getattr(updated, "original_interest_rate", None),
        getattr(updated, "original_commission_rate", None),
    ) == (
        Decimal("12.00"),
        Decimal("6.00"),
    )


def test_the_openapi_document_names_the_two_originals_on_a_report_row(stack):
    schema = stack.client.get("/api/openapi.json").json()["components"]["schemas"]

    record = schema["ReportRecordDTO"]["properties"]

    assert {"original_interest_rate", "original_commission_rate"} <= set(record)
