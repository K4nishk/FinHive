"""Wave 2b, lane R1: GetSecurityPage, GetSecurity and GetSecurityFacets against a fake unit of work."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from loan_manager.application.dtos.security_read_dto import SecurityPageQueryDTO
from loan_manager.application.use_cases.securities.get_security import GetSecurity
from loan_manager.application.use_cases.securities.get_security_facets import GetSecurityFacets
from loan_manager.application.use_cases.securities.get_security_page import GetSecurityPage
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import CalculationMode, SecurityStatus

NOW = datetime(2026, 1, 1)


def security(ref, amount=1000, due=None, status=SecurityStatus.ACTIVE, name="b", group=None):
    return Security(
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
    def __init__(self, securities, reports=()):
        self.securities = self
        self.reports = self
        self._securities, self._reports = securities, list(reports)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_all_active(self, filters=None):
        return list(self._securities)

    def get_by_reference_id(self, ref):
        return next((x for x in self._securities if str(x.reference_id) == ref), None)

    def get_all_pending(self):
        return self._reports


def page(securities, **kw):
    return GetSecurityPage(lambda: Uow(securities)).execute(SecurityPageQueryDTO(**kw))


def refs(result):
    return [x.reference_id for x in result.items]


def test_reference_order_is_numeric_so_1000_follows_999():
    got = page([security("2026_01_1000"), security("2026_01_999"), security("2026_01_002")])
    assert refs(got) == ["2026_01_002", "2026_01_999", "2026_01_1000"]


def test_equal_sort_values_keep_reference_order_ascending_or_descending():
    securities = [
        security("2026_01_003", 5),
        security("2026_01_001", 5),
        security("2026_01_002", 5),
    ]
    assert refs(page(securities, sort="amount", descending=True)) == [
        "2026_01_001",
        "2026_01_002",
        "2026_01_003",
    ]


def test_missing_values_sort_last_in_both_directions():
    securities = [
        security("2026_01_001"),
        security("2026_01_002", due=date(2026, 3, 1)),
        security("2026_01_003", due=date(2026, 2, 1)),
    ]
    assert refs(page(securities, sort="due_date"))[-1] == "2026_01_001"
    assert refs(page(securities, sort="due_date", descending=True)) == [
        "2026_01_002",
        "2026_01_003",
        "2026_01_001",
    ]


def test_a_page_after_a_reference_resumes_behind_it_and_reports_more():
    securities = [security(f"2026_01_{i:03d}") for i in range(1, 6)]
    got = page(securities, limit=2, after_ref="2026_01_002")
    assert refs(got) == ["2026_01_003", "2026_01_004"] and got.has_more and got.total == 5
    last = page(securities, limit=2, after_ref="2026_01_004")
    assert refs(last) == ["2026_01_005"] and not last.has_more


def test_a_vanished_reference_falls_back_to_the_offset():
    securities = [security(f"2026_01_{i:03d}") for i in range(1, 6)]
    assert refs(page(securities, limit=2, after_ref="2026_01_099", after_offset=3)) == [
        "2026_01_004",
        "2026_01_005",
    ]


def test_status_and_date_filters_drop_securities_without_the_date():
    securities = [
        security("2026_01_001", due=date(2026, 5, 1), status=SecurityStatus.OVERDUE),
        security("2026_01_002", due=date(2026, 9, 1)),
        security("2026_01_003"),
    ]
    assert refs(page(securities, status=SecurityStatus.OVERDUE)) == ["2026_01_001"]
    assert refs(page(securities, due_from=date(2026, 6, 1))) == ["2026_01_002"]


def test_detail_is_none_for_an_unknown_reference_and_flags_a_pending_paidoff():
    reports = [
        Report(CalculationMode.PAIDOFF, ["2026_01_001"]),
        Report(CalculationMode.MONTHLY, ["2026_01_002"]),
    ]
    uc = GetSecurity(lambda: Uow([security("2026_01_001"), security("2026_01_002")], reports))
    assert uc.execute("2026_01_009") is None
    assert uc.execute("2026_01_001").paidoff_pending is True
    assert uc.execute("2026_01_002").paidoff_pending is False  # a Monthly report is not a paid-off


def test_facets_values_blanks_and_year_months():
    securities = [
        security("2026_01_001", 30, due=date(2026, 5, 1), group="x"),
        security("2026_01_002", 20, due=date(2026, 2, 1), group="x"),
        security("2025_12_003", 20, due=date(2027, 1, 1)),
    ]
    uc = GetSecurityFacets(lambda: Uow(securities))
    assert uc.execute("amount").values == [20, 30]
    group = uc.execute("depositor_group")
    assert group.values == ["x"] and group.has_blank is True
    assert uc.execute("due_date").years == {"2026": [2, 5], "2027": [1]}
    assert uc.execute("status").values == ["Active"]


def test_facets_refuse_a_field_off_the_list():
    with pytest.raises(ValueError):
        GetSecurityFacets(lambda: Uow([])).execute("id")


def test_lookup_entries_keep_one_entry_per_value_and_group_pair_lowercased():
    from loan_manager.application.use_cases.securities.get_lookup_entries import GetLookupEntries

    class Repo:
        def get_value_group_pairs(self, field, group_field, active_only=True):
            assert (field, group_field) == ("depositor_name", "depositor_group")
            return [("Meera", None), ("Meera", "Iyer Trust"), ("Zed", "z")]

    class U:
        securities = Repo()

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
