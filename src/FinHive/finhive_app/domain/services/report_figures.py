"""The sums of one report row, by list. The one place where the two lists' rules part.

Securities (unchanged): `InterestCalculator`; a day is 1/30 of a month, paise are kept.

Deposits (the owner's rule of 2026-12-23, which replaces Q210):
- Interest = amount x rate/100 x days/365, or x months/12. Commission is the same with its rate.
- TDS = 10% of the interest, when the row has TDS.
- CHQ = Interest - TDS. Balance = Interest - Commission.
- Each figure is rounded to the nearest whole rupee, half up, before the next one uses it.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from finhive_app.domain.services.interest_calculator import InterestCalculator
from finhive_app.domain.value_objects.status import ExtensionPeriodUnit, ReportList

DEPOSIT_DAYS_IN_A_YEAR = 365
DEPOSIT_TDS = Decimal("0.1")
_RUPEE = Decimal("1")
_PAISE = Decimal("0.01")


@dataclass(frozen=True)
class Figures:
    interest: Decimal
    commission: Decimal
    tds: Decimal
    chq: Decimal


def work_out(
    list_name: ReportList,
    amount: int,
    interest_rate: Decimal,
    commission_rate: Decimal,
    period: int,
    unit: ExtensionPeriodUnit,
    tds_flag: bool,
) -> Figures:
    if list_name is ReportList.DEPOSITS:
        interest = _deposit_share(amount, interest_rate, period, unit)
        commission = _deposit_share(amount, commission_rate, period, unit)
        tds = _rupees(interest * DEPOSIT_TDS) if tds_flag else Decimal("0.00")
        return Figures(interest, commission, tds, interest - tds)
    interest = InterestCalculator.calculate(amount, interest_rate, period, unit)
    commission = InterestCalculator.calculate(amount, commission_rate, period, unit)
    tds = InterestCalculator.calculate_tds(interest) if tds_flag else Decimal("0.00")
    return Figures(interest, commission, tds, InterestCalculator.calculate_chq(interest, tds))


def balance(
    list_name: ReportList, interest: Decimal | None, commission: Decimal | None
) -> Decimal | None:
    """The Deposits column Balance. None for a security, whose report has no such column. It is
    worked out from the two stored figures, never stored itself, so it cannot disagree."""
    if list_name is not ReportList.DEPOSITS or interest is None or commission is None:
        return None
    return interest - commission


def _deposit_share(
    amount: int, rate: Decimal, period: int, unit: ExtensionPeriodUnit
) -> Decimal:
    in_a_year = 12 if unit == ExtensionPeriodUnit.MONTHS else DEPOSIT_DAYS_IN_A_YEAR
    return _rupees(Decimal(amount) * rate * period / (100 * in_a_year))


def _rupees(value: Decimal) -> Decimal:
    """The nearest whole rupee, half up, with the two places every stored amount has."""
    return value.quantize(_RUPEE, rounding=ROUND_HALF_UP).quantize(_PAISE)
