"""security_ordering unit tests (KCH-105): numeric rank, decimal totals, name sort.

Works across both Security (amount: Money, reference_id: ReferenceId) and SecurityDTO
(amount: int, reference_id: str) via duck typing.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.dtos.security_dto import SecurityDTO
from loan_manager.domain.entities.security import Security
from loan_manager.domain.services.security_ordering import (
    rank_by_amount,
    sort_by_name,
    total_amount,
)
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus


def _security(
    ref: str,
    amount: int,
    borrower_name: str = "borrower",
    borrower_group: str = "group",
    depositor_name: str = "depositor",
    depositor_group: str | None = "dgroup",
) -> Security:
    return Security(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=borrower_name,
        borrower_group=borrower_group,
        depositor_name=depositor_name,
        depositor_group=depositor_group,
        amount=Money(amount),
        giving_date=date(2026, 1, 1),
        due_period=1,
        due_date=date(2026, 2, 1),
        status=SecurityStatus.ACTIVE,
        is_active=True,
        created_at=datetime(2026, 1, 1, 0, 0, 0),
        updated_at=datetime(2026, 1, 1, 0, 0, 0),
    )


def _security_dto(ref: str, amount: int, **overrides) -> SecurityDTO:
    fields = {
        "id": None,
        "reference_id": ref,
        "borrower_name": "borrower",
        "borrower_group": "group",
        "depositor_name": "depositor",
        "depositor_group": "dgroup",
        "amount": amount,
        "giving_date": date(2026, 1, 1),
        "due_period": 1,
        "due_date": date(2026, 2, 1),
        "status": SecurityStatus.ACTIVE,
        "is_active": True,
        "created_at": datetime(2026, 1, 1, 0, 0, 0),
        "updated_at": datetime(2026, 1, 1, 0, 0, 0),
    }
    fields.update(overrides)
    return SecurityDTO.model_construct(**fields)


class TestRankByAmount:
    def test_rank_by_amount_is_numeric_not_lexicographic(self):
        # Lexicographically ("10000" < "9000" < "950") a str-keyed descending sort
        # yields [950, 9000, 10000] -- wrong. Numeric descending is [10000, 9000, 950].
        securities = [
            _security("2026_01_001", 9000),
            _security("2026_01_002", 10000),
            _security("2026_01_003", 950),
        ]
        ranked = rank_by_amount(securities)
        assert [int(security.amount) for security in ranked] == [10000, 9000, 950]

    def test_rank_by_amount_ascending_and_limit_slices_after_sort(self):
        # Original order deliberately not amount-sorted: slicing first 2 *before*
        # sorting would give amounts [700, 100] -> sorted [100, 700] (wrong).
        # Sorting first then slicing gives the true two smallest: [100, 300].
        securities = [_security("2026_01_001", 700), _security("2026_01_002", 100),
                  _security("2026_01_003", 500), _security("2026_01_004", 300)]
        ranked = rank_by_amount(securities, descending=False, limit=2)
        assert [int(security.amount) for security in ranked] == [100, 300]

    def test_rank_by_amount_ties_are_stable_by_reference_id(self):
        # All amounts tie; input order is scrambled relative to reference_id.
        # Ties must resolve to ascending reference_id regardless of input order.
        securities = [
            _security("2026_01_003", 1000),
            _security("2026_01_001", 1000),
            _security("2026_01_002", 1000),
        ]
        ranked = rank_by_amount(securities)
        expected = ["2026_01_001", "2026_01_002", "2026_01_003"]
        assert [str(security.reference_id) for security in ranked] == expected

    def test_rank_by_amount_negative_limit_rejected(self):
        securities = [_security("2026_01_001", 100)]
        with pytest.raises(ValueError):
            rank_by_amount(securities, limit=-1)

    def test_rank_by_amount_ties_are_stable_ascending(self):
        # Same property as the descending-tie test above, but for descending=False:
        # ties must still resolve to ascending reference_id.
        securities = [
            _security("2026_01_003", 500),
            _security("2026_01_001", 500),
            _security("2026_01_002", 500),
        ]
        ranked = rank_by_amount(securities, descending=False)
        expected = ["2026_01_001", "2026_01_002", "2026_01_003"]
        assert [str(security.reference_id) for security in ranked] == expected

    def test_rank_by_amount_works_with_security_dto(self):
        # Duck typing: SecurityDTO.amount is a bare int, reference_id is a bare str.
        dtos = [
            _security_dto("2026_01_001", 9000),
            _security_dto("2026_01_002", 10000),
            _security_dto("2026_01_003", 950),
        ]
        ranked = rank_by_amount(dtos)
        assert [security.amount for security in ranked] == [10000, 9000, 950]


class TestTotalAmount:
    def test_total_amount_returns_decimal_quantised_2dp(self):
        securities = [_security("2026_01_001", 9000), _security("2026_01_002", 10000)]
        result = total_amount(securities)
        assert isinstance(result, Decimal)
        assert str(result) == "19000.00"
        assert result.as_tuple().exponent == -2

        # Empty case folded in here: quantize is what makes it a 2dp Decimal, not a
        # bare int 0; the "drop quantize" fail-first above covers both assertions.
        empty = total_amount([])
        assert empty == Decimal("0.00")
        assert str(empty) == "0.00"

    def test_total_amount_accepts_money_and_int_amounts(self):
        mixed = [_security("2026_01_001", 100), _security_dto("2026_01_002", 200)]
        result = total_amount(mixed)
        assert result == Decimal("300.00")

    def test_total_amount_rejects_non_integer_amount(self):
        # Money is a plain (unvalidated-by-type) dataclass; a caller could smuggle a
        # float/Decimal into it. Unwrapping must reject that, not truncate it.
        security = _security("2026_01_001", 100)
        object.__setattr__(security.amount, "amount", 1.9)
        with pytest.raises(TypeError):
            total_amount([security])


class TestSortByName:
    def test_sort_by_name_is_case_insensitive_alphabetical(self):
        securities = [
            _security("2026_01_001", 100, borrower_name="Zara"),
            _security("2026_01_002", 100, borrower_name="adam"),
            _security("2026_01_003", 100, borrower_name="Beta"),
        ]
        ranked = sort_by_name(securities, "borrower_name")
        assert [security.borrower_name for security in ranked] == ["adam", "Beta", "Zara"]

    def test_sort_by_name_rejects_unknown_field(self):
        securities = [_security("2026_01_001", 100)]
        with pytest.raises(ValueError):
            sort_by_name(securities, "notes")

    def test_sort_by_name_ties_are_stable_by_reference_id(self):
        # All names tie; input order is scrambled relative to reference_id.
        securities = [
            _security("2026_01_003", 100, borrower_name="same"),
            _security("2026_01_001", 100, borrower_name="same"),
            _security("2026_01_002", 100, borrower_name="same"),
        ]
        ranked = sort_by_name(securities, "borrower_name")
        expected = ["2026_01_001", "2026_01_002", "2026_01_003"]
        assert [str(security.reference_id) for security in ranked] == expected

    def test_sort_by_name_descending_ties_still_ascending_by_reference_id(self):
        # Two securities tie on name "same" (scrambled refs); one distinct "alpha" sorts
        # after them under descending=True. Ties stay ascending by reference_id
        # regardless of descending; forcing reverse=False would flip the "alpha" vs
        # "same" group order and fail this.
        securities = [
            _security("2026_01_003", 100, borrower_name="same"),
            _security("2026_01_001", 100, borrower_name="same"),
            _security("2026_01_002", 100, borrower_name="alpha"),
        ]
        ranked = sort_by_name(securities, "borrower_name", descending=True)
        assert [security.borrower_name for security in ranked] == ["same", "same", "alpha"]
        assert [str(security.reference_id) for security in ranked] == [
            "2026_01_001", "2026_01_003", "2026_01_002",
        ]

    def test_sort_by_name_none_group_sorts_first_without_crash(self):
        # depositor_group=None must not crash the sort; it sorts as "" (first,
        # ascending) rather than raising on a bare None.casefold().
        securities = [
            _security("2026_01_001", 100, depositor_group="zeta"),
            _security("2026_01_002", 100, depositor_group=None),
        ]
        ranked = sort_by_name(securities, "depositor_group")
        assert [security.depositor_group for security in ranked] == [None, "zeta"]
