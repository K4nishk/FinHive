"""Wave 2b, lane R1: GetLoanPage, GetLoan and GetLoanFacets against a fake unit of work."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from loan_manager.application.dtos.loan_read_dto import LoanPageQueryDTO
from loan_manager.application.use_cases.loans.get_loan import GetLoan
from loan_manager.application.use_cases.loans.get_loan_facets import GetLoanFacets
from loan_manager.application.use_cases.loans.get_loan_page import GetLoanPage
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import CalculationMode, LoanStatus

NOW = datetime(2026, 1, 1)


def loan(ref, amount=1000, due=None, status=LoanStatus.ACTIVE, name="b", group=None):
    return Loan(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=name,
        borrower_group="g",
        depositor_name="d",
        depositor_group=group,
        amount=Money(amount),
        giving_date=date(2026, 1, 1),
        due_period=None,
        due_date=due,
        status=status,
        is_active=True,
        created_at=NOW,
        updated_at=NOW,
    )


class Rec:
    def __init__(self, ref):
        self.reference_id = ref


class Report:
    def __init__(self, mode, refs):
        self.report_mode = mode
        self.records = [Rec(r) for r in refs]


class Uow:
    def __init__(self, loans, reports=()):
        self.loans = self
        self.reports = self
        self._loans, self._reports = loans, list(reports)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_all_active(self, filters=None):
        return list(self._loans)

    def get_by_reference_id(self, ref):
        return next((x for x in self._loans if str(x.reference_id) == ref), None)

    def get_all_pending(self):
        return self._reports


def page(loans, **kw):
    return GetLoanPage(lambda: Uow(loans)).execute(LoanPageQueryDTO(**kw))


def refs(result):
    return [x.reference_id for x in result.items]


def test_reference_order_is_numeric_so_1000_follows_999():
    got = page([loan("2026_01_1000"), loan("2026_01_999"), loan("2026_01_002")])
    assert refs(got) == ["2026_01_002", "2026_01_999", "2026_01_1000"]


def test_equal_sort_values_keep_reference_order_ascending_or_descending():
    loans = [loan("2026_01_003", 5), loan("2026_01_001", 5), loan("2026_01_002", 5)]
    assert refs(page(loans, sort="amount", descending=True)) == [
        "2026_01_001",
        "2026_01_002",
        "2026_01_003",
    ]


def test_missing_values_sort_last_in_both_directions():
    loans = [
        loan("2026_01_001"),
        loan("2026_01_002", due=date(2026, 3, 1)),
        loan("2026_01_003", due=date(2026, 2, 1)),
    ]
    assert refs(page(loans, sort="due_date"))[-1] == "2026_01_001"
    assert refs(page(loans, sort="due_date", descending=True)) == [
        "2026_01_002",
        "2026_01_003",
        "2026_01_001",
    ]


def test_a_page_after_a_reference_resumes_behind_it_and_reports_more():
    loans = [loan(f"2026_01_{i:03d}") for i in range(1, 6)]
    got = page(loans, limit=2, after_ref="2026_01_002")
    assert refs(got) == ["2026_01_003", "2026_01_004"] and got.has_more and got.total == 5
    last = page(loans, limit=2, after_ref="2026_01_004")
    assert refs(last) == ["2026_01_005"] and not last.has_more


def test_a_vanished_reference_falls_back_to_the_offset():
    loans = [loan(f"2026_01_{i:03d}") for i in range(1, 6)]
    assert refs(page(loans, limit=2, after_ref="2026_01_099", after_offset=3)) == [
        "2026_01_004",
        "2026_01_005",
    ]


def test_status_and_date_filters_drop_loans_without_the_date():
    loans = [
        loan("2026_01_001", due=date(2026, 5, 1), status=LoanStatus.OVERDUE),
        loan("2026_01_002", due=date(2026, 9, 1)),
        loan("2026_01_003"),
    ]
    assert refs(page(loans, status=LoanStatus.OVERDUE)) == ["2026_01_001"]
    assert refs(page(loans, due_from=date(2026, 6, 1))) == ["2026_01_002"]


def test_detail_is_none_for_an_unknown_reference_and_flags_a_pending_paidoff():
    reports = [
        Report(CalculationMode.PAIDOFF, ["2026_01_001"]),
        Report(CalculationMode.MONTHLY, ["2026_01_002"]),
    ]
    uc = GetLoan(lambda: Uow([loan("2026_01_001"), loan("2026_01_002")], reports))
    assert uc.execute("2026_01_009") is None
    assert uc.execute("2026_01_001").paidoff_pending is True
    assert uc.execute("2026_01_002").paidoff_pending is False  # a Monthly report is not a paid-off


def test_facets_values_blanks_and_year_months():
    loans = [
        loan("2026_01_001", 30, due=date(2026, 5, 1), group="x"),
        loan("2026_01_002", 20, due=date(2026, 2, 1), group="x"),
        loan("2025_12_003", 20, due=date(2027, 1, 1)),
    ]
    uc = GetLoanFacets(lambda: Uow(loans))
    assert uc.execute("amount").values == [20, 30]
    group = uc.execute("depositor_group")
    assert group.values == ["x"] and group.has_blank is True
    assert uc.execute("due_date").years == {"2026": [2, 5], "2027": [1]}
    assert uc.execute("status").values == ["Active"]


def test_facets_refuse_a_field_off_the_list():
    with pytest.raises(ValueError):
        GetLoanFacets(lambda: Uow([])).execute("id")


def test_lookup_entries_keep_one_entry_per_value_and_group_pair_lowercased():
    from loan_manager.application.use_cases.loans.get_lookup_entries import GetLookupEntries

    class Repo:
        def get_value_group_pairs(self, field, group_field, active_only=True):
            assert (field, group_field) == ("depositor_name", "depositor_group")
            return [("Meera", None), ("Meera", "Iyer Trust"), ("Zed", "z")]

    class U:
        loans = Repo()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    got = GetLookupEntries(lambda: U()).execute("depositor_name")
    assert [(e.value, e.group) for e in got] == [
        ("meera", None),
        ("meera", "iyer trust"),
        ("zed", "z"),
    ]
    with pytest.raises(ValueError):
        GetLookupEntries(lambda: U()).execute("amount")
