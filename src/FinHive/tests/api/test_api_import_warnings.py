"""The import preview's warnings: a row that would add a second copy of something. A warning is not a
refusal, so the commit still adds the row. Real Container on a throwaway ledger; made-up data only.
"""

from __future__ import annotations

import logging
from datetime import date

import pytest
from finhive_app.application.interfaces.clock import FixedClock
from sqlalchemy import event
from tests.api.test_api_import_deposits import commit, refs, row, sheet, stack, upload  # noqa: F401

LISTS = [("securities", "2026_05_001"), ("deposits", "D2026_05_1")]


def preview(stack, target, *rows):  # noqa: F811 - the fixture's name
    answer = upload(stack, sheet(*rows), target)
    assert answer.status_code == 201, answer.text
    return answer.json()["preview"], answer.json()["import_id"]


def existing(line, reference):
    return {
        "code": "same_as_existing",
        "line": line,
        "field": None,
        "reference_id": reference,
        "other_line": None,
    }


def repeated(line, other):
    return {
        "code": "same_as_row",
        "line": line,
        "field": None,
        "reference_id": None,
        "other_line": other,
    }


@pytest.mark.parametrize("target, reference", LISTS)
def test_the_same_file_twice_warns_with_the_existing_id_and_can_still_be_committed(
    stack, target, reference  # noqa: F811
):
    first, import_id = preview(stack, target, row())
    assert (first["warnings"], first["total_warnings"]) == ([], 0)
    assert commit(stack, import_id).status_code == 200
    # The blind index ignores case and outer spaces, so the warning does too.
    again, import_id = preview(stack, target, row(name=" MADE up "))
    assert again["warnings"] == [existing(2, reference)]
    assert (again["total_new"], again["total_invalid"], again["total_warnings"]) == (1, 0, 1)
    assert commit(stack, import_id).json()["inserted"] == 1
    assert len(refs(stack, target)) == 2


def test_the_other_list_is_not_compared(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", row())
    commit(stack, import_id)
    assert preview(stack, "deposits", row())[0]["warnings"] == []


@pytest.mark.parametrize(
    "changed",
    [
        ",someone else,grp,dep,100,2026-05-01,2026-09-01",
        ",made up,grp,other,100,2026-05-01,2026-09-01",
        ",made up,grp,dep,101,2026-05-01,2026-09-01",
        ",made up,grp,dep,100,2026-05-02,2026-09-01",
        ",made up,grp,dep,100,2026-05-01,",
    ],
)
def test_a_row_that_differs_in_one_of_the_five_is_no_copy(stack, changed):  # noqa: F811
    _, import_id = preview(stack, "securities", row())
    commit(stack, import_id)
    assert preview(stack, "securities", changed, row(amount=7))[0]["warnings"] == []


def undated(name="made up", depositor="dep", amount=100, due="2026-09-01"):
    return f",{name},grp,{depositor},{amount},,{due}"


@pytest.mark.parametrize("target, reference", LISTS)
def test_a_blank_giving_date_warns_on_a_later_day_and_can_still_be_committed(
    stack, target, reference  # noqa: F811
):
    _, import_id = preview(stack, target, undated())
    commit(stack, import_id)
    assert preview(stack, target, undated())[0]["warnings"] == [existing(2, reference)]
    stack.container.clock = FixedClock(date(2026, 6, 20))
    again, import_id = preview(stack, target, undated())
    assert again["warnings"] == [existing(2, reference)]
    assert commit(stack, import_id).json()["inserted"] == 1
    assert len(refs(stack, target)) == 2


def test_a_blank_giving_date_still_needs_the_other_four_to_agree(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", undated())
    commit(stack, import_id)
    stack.container.clock = FixedClock(date(2026, 6, 20))
    others = [
        undated(name="someone else"),
        undated(depositor="other"),
        undated(amount=101),
        undated(due=""),
    ]
    assert preview(stack, "securities", *others)[0]["warnings"] == []


def test_a_row_with_a_date_does_not_match_an_entry_of_another_date(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", undated())  # stored as 2026-05-15
    commit(stack, import_id)
    assert preview(stack, "securities", row())[0]["warnings"] == []


@pytest.mark.parametrize("target, _", LISTS)
def test_inside_one_file_a_blank_giving_date_matches_a_row_of_any_date(
    stack, target, _  # noqa: F811
):
    today = ",made up,grp,dep,100,2026-05-15,2026-09-01"
    for rows, expected in [
        ((row(), undated()), [repeated(3, 2)]),
        ((undated(), row()), [repeated(2, 3)]),
        ((undated(), undated()), [repeated(3, 2)]),
        ((undated(), today), [repeated(3, 2)]),  # one warning for the pair, not two
        ((undated(), row(amount=101)), []),
    ]:
        assert preview(stack, target, *rows)[0]["warnings"] == expected


def test_the_number_of_queries_does_not_grow_with_the_rows(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", *(undated(amount=n) for n in range(1, 31)))
    commit(stack, import_id)
    stack.container.clock = FixedClock(date(2026, 6, 20))
    sent = []

    def count(*_args):
        sent.append(1)

    with stack.container.get_uow() as uow:
        engine = uow._session.get_bind()
    counts = []
    event.listen(engine, "before_cursor_execute", count)
    try:
        for size in (2, 30):
            sent.clear()
            got, _ = preview(stack, "securities", *(undated(amount=n) for n in range(1, size + 1)))
            assert got["total_warnings"] == size
            counts.append(len(sent))
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert counts[0] == counts[1] > 0


def test_a_row_equal_to_another_row_of_the_file_names_that_row(stack):  # noqa: F811
    got, _ = preview(stack, "securities", row(), row(amount=5), row(), row())
    assert got["warnings"] == [repeated(4, 2), repeated(5, 2)]
    # A row with its own id is never warned about; the row without one is, wherever it stands.
    got, _ = preview(stack, "securities", row(), row("2026_05_090"))
    assert got["warnings"] == [repeated(2, 3)]


def test_a_row_that_names_its_id_and_a_row_that_is_skipped_get_no_warning(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", row())
    commit(stack, import_id)
    bad = ",made up,grp,dep,1.5,2026-05-01,2026-09-01"
    got, _ = preview(stack, "securities", row("2026_05_001"), bad)
    assert got["warnings"] == []


def test_a_paid_off_entry_counts_too(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", row())
    commit(stack, import_id)
    with stack.container.get_uow() as uow:
        uow.securities.set_inactive("2026_05_001")
        uow.commit()
    assert preview(stack, "securities", row())[0]["warnings"] == [existing(2, "2026_05_001")]


def test_a_long_list_is_cut_but_counted_and_no_cell_text_is_sent_or_logged(
    stack, caplog  # noqa: F811
):
    caplog.set_level(logging.DEBUG)
    rows = [row(name="zorbaxquill", amount=7654321) for _ in range(203)]
    answer = upload(stack, sheet(*rows), "securities")
    got = answer.json()["preview"]
    assert (len(got["warnings"]), got["total_warnings"]) == (200, 202)
    for text in (answer.text, caplog.text):
        assert "zorbaxquill" not in text and "7654321" not in text


@pytest.mark.parametrize("target, reference", LISTS)
def test_a_second_replacement_while_one_waits_is_a_warning_and_can_still_be_queued(
    stack, target, reference  # noqa: F811
):
    _, import_id = preview(stack, target, row())
    commit(stack, import_id)
    first, import_id = preview(stack, target, row(reference, amount=200))
    assert first["warnings"] == []
    assert commit(stack, import_id).status_code == 202
    second, import_id = preview(stack, target, row(reference, amount=300), row(amount=8))
    assert second["warnings"] == [
        {
            "code": "replacement_waiting",
            "line": 2,
            "field": "reference_id",
            "reference_id": reference,
            "other_line": None,
        }
    ]
    assert second["total_replace"] == 1
    assert commit(stack, import_id).status_code == 202


def test_only_a_replacement_that_still_waits_gives_the_warning(stack):  # noqa: F811
    _, import_id = preview(stack, "securities", row())
    commit(stack, import_id)
    paid = stack.client.post(
        "/api/securities/2026_05_001/paid-off",
        json={"paidoff_date": "2026-05-20", "interest_rate": "12"},
        headers=stack.auth(),
    )
    assert paid.status_code == 201, paid.text  # another kind of change waits
    got, import_id = preview(stack, "securities", row("2026_05_001", amount=200))
    assert got["warnings"] == []
    report_id = commit(stack, import_id).json()["report_id"]
    with stack.container.get_uow() as uow:
        uow.reports.mark_declined(report_id)
        uow.commit()
    assert preview(stack, "securities", row("2026_05_001", amount=200))[0]["warnings"] == []
