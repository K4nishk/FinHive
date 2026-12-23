"""The Deposits sums (the owner's rule of 2026-12-23), and that the Securities sums did not move."""

from __future__ import annotations

from decimal import Decimal as D

import pytest
from finhive_app.domain.services.report_figures import balance, work_out
from finhive_app.domain.value_objects.status import ExtensionPeriodUnit, ReportList

DAYS, MONTHS = ExtensionPeriodUnit.DAYS, ExtensionPeriodUnit.MONTHS
SECURITIES, DEPOSITS = ReportList.SECURITIES, ReportList.DEPOSITS


def _row(list_name, amount, interest, commission, period, unit, tds):
    f = work_out(list_name, amount, D(interest), D(commission), period, unit, tds)
    return [f.interest, f.tds, f.chq, f.commission, balance(list_name, f.interest, f.commission)]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        # 1,25,000 x 12% x 90/365 = 3,698.63. The first row of the demo the owner checked.
        ((125_000, "12", "1.8", 90, DAYS, True), ["3699", "370", "3329", "555", "3144"]),
        ((125_000, "12", "2.4", 90, DAYS, True), ["3699", "370", "3329", "740", "2959"]),
        # Without TDS the cheque is the whole interest; the balance does not move.
        ((125_000, "12", "1.8", 90, DAYS, False), ["3699", "0", "3699", "555", "3144"]),
        ((100_000, "12", "0", 365, DAYS, False), ["12000", "0", "12000", "0", "12000"]),
        ((100_000, "12", "6", 3, MONTHS, True), ["3000", "300", "2700", "1500", "1500"]),
        # Half a rupee goes up: 100 x 6% x 1/12 = 0.50.
        ((100, "6", "0", 1, MONTHS, False), ["1", "0", "1", "0", "1"]),
        # TDS is 10% of the ROUNDED interest: 25 -> 2.5 -> 3.
        ((1_000, "10", "0", 3, MONTHS, True), ["25", "3", "22", "0", "25"]),
        # A commission above the interest: the balance is negative, never hidden.
        ((100_000, "1", "2", 12, MONTHS, False), ["1000", "0", "1000", "2000", "-1000"]),
        ((125_000, "12", "1.8", 0, DAYS, True), ["0", "0", "0", "0", "0"]),
    ],
)
def test_deposits(row, expected):
    assert _row(DEPOSITS, *row) == [D(x) for x in expected]


def test_securities_keep_their_rule_and_their_paise():
    # a day is 1/30 of a month: 1,00,000 at 12% for 30 days is 1,000.00
    assert _row(SECURITIES, 100_000, "12", "6", 30, DAYS, True) == [
        D("1000.00"), D("100.00"), D("900.00"), D("500.00"), None,
    ]
    assert _row(SECURITIES, 125_001, "12", "1.8", 90, DAYS, True)[0] == D("3750.03")
