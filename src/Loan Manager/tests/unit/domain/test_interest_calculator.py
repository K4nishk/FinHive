"""InterestCalculator unit tests."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit


class TestInterestCalculatorMonthly:
    def test_basic_monthly(self):
        # (10000 * 12 * 3) / (12 * 100) = 300.00
        result = InterestCalculator.calculate_monthly(10000, Decimal("12"), 3)
        assert result == Decimal("300.00")

    def test_monthly_single_period(self):
        # (10000 * 12 * 1) / 1200 = 100.00
        result = InterestCalculator.calculate_monthly(10000, Decimal("12"), 1)
        assert result == Decimal("100.00")

    def test_monthly_large_amount(self):
        # (100000 * 18 * 6) / 1200 = 9000.00
        result = InterestCalculator.calculate_monthly(100000, Decimal("18"), 6)
        assert result == Decimal("9000.00")

    def test_monthly_fractional_rate(self):
        # (10000 * 7.5 * 4) / 1200 = 250.00
        result = InterestCalculator.calculate_monthly(10000, Decimal("7.5"), 4)
        assert result == Decimal("250.00")


class TestInterestCalculatorDaily:
    """The client's day formula (Q187): amount x (rate / (100 x 12)) x (days / 30), which is
    amount x rate x days / 36000. A 30-day period earns exactly one month."""

    def test_basic_daily(self):
        # (10000 * 12 * 90) / 36000 = 300.00 (three months of 30 days)
        result = InterestCalculator.calculate_daily(10000, Decimal("12"), 90)
        assert result == Decimal("300.00")

    def test_daily_single_day(self):
        # (10000 * 12 * 1) / 36000 = 3.333... -> 3.33
        result = InterestCalculator.calculate_daily(10000, Decimal("12"), 1)
        assert result == Decimal("3.33")

    def test_daily_full_year(self):
        # (10000 * 12 * 365) / 36000 = 1216.666... -> 1216.67 (a 365-day year is not 360 days)
        result = InterestCalculator.calculate_daily(10000, Decimal("12"), 365)
        assert result == Decimal("1216.67")

    def test_thirty_days_is_exactly_one_month(self):
        # 1,00,000 at 12% for 30 days: 1,000.00 -- the same as one month
        daily = InterestCalculator.calculate_daily(100000, Decimal("12"), 30)
        assert daily == Decimal("1000.00")
        assert daily == InterestCalculator.calculate_monthly(100000, Decimal("12"), 1)

    def test_forty_five_days_is_a_month_and_a_half(self):
        result = InterestCalculator.calculate_daily(100000, Decimal("12"), 45)
        assert result == Decimal("1500.00")

    def test_a_half_paisa_rounds_up_once_at_the_end(self):
        # 25 x 12 x 3 / 36000 = 0.025 -> 0.03 (half up, not half even)
        assert InterestCalculator.calculate_daily(25, Decimal("12"), 3) == Decimal("0.03")

    def test_the_formula_reads_as_the_clients_three_factors(self):
        amount, rate, days = 123456, Decimal("13.5"), 47
        client = Decimal(amount) * (rate / (Decimal(100) * 12)) * (Decimal(days) / 30)
        assert InterestCalculator.calculate_daily(amount, rate, days) == client.quantize(
            Decimal("0.01"), rounding="ROUND_HALF_UP"
        )


class TestTdsAndChq:
    def test_tds_basic(self):
        # 0.1 * 300 = 30.00
        result = InterestCalculator.calculate_tds(Decimal("300.00"))
        assert result == Decimal("30.00")

    def test_tds_fractional(self):
        # 0.1 * 295.89 = 29.589 -> 29.59
        result = InterestCalculator.calculate_tds(Decimal("295.89"))
        assert result == Decimal("29.59")

    def test_chq_basic(self):
        # 300 - 30 = 270.00
        result = InterestCalculator.calculate_chq(Decimal("300.00"), Decimal("30.00"))
        assert result == Decimal("270.00")

    def test_chq_with_fractional(self):
        # 295.89 - 29.59 = 266.30
        result = InterestCalculator.calculate_chq(Decimal("295.89"), Decimal("29.59"))
        assert result == Decimal("266.30")


class TestCalculateDispatch:
    def test_dispatch_monthly(self):
        result = InterestCalculator.calculate(10000, Decimal("12"), 3, ExtensionPeriodUnit.MONTHS)
        assert result == Decimal("300.00")

    def test_dispatch_daily(self):
        result = InterestCalculator.calculate(10000, Decimal("12"), 90, ExtensionPeriodUnit.DAYS)
        assert result == Decimal("300.00")


class TestBothOrchestrator:
    def test_single_monthly_record(self):
        records = [{
            "amount": 10000,
            "interest_rate": Decimal("12"),
            "commission_rate": Decimal("6"),
            "extension_period": 3,
            "extension_period_unit": ExtensionPeriodUnit.MONTHS,
            "tds_flag": True,
        }]
        results = InterestCalculator.calculate_both_orchestrator(records)
        assert len(results) == 1
        r = results[0]
        assert r["interest_amount"] == Decimal("300.00")
        # commission: (10000 * 6 * 3) / 1200 = 150.00
        assert r["commission_amount"] == Decimal("150.00")
        assert r["tds_amount"] == Decimal("30.00")
        assert r["chq_amount"] == Decimal("270.00")

    def test_mixed_units(self):
        records = [
            {
                "amount": 10000,
                "interest_rate": Decimal("12"),
                "commission_rate": Decimal("0"),
                "extension_period": 3,
                "extension_period_unit": ExtensionPeriodUnit.MONTHS,
                "tds_flag": False,
            },
            {
                "amount": 10000,
                "interest_rate": Decimal("12"),
                "commission_rate": Decimal("0"),
                "extension_period": 90,
                "extension_period_unit": ExtensionPeriodUnit.DAYS,
                "tds_flag": False,
            },
        ]
        results = InterestCalculator.calculate_both_orchestrator(records)
        assert results[0]["interest_amount"] == Decimal("300.00")
        assert results[1]["interest_amount"] == Decimal("300.00")

    def test_no_tds(self):
        records = [{
            "amount": 10000,
            "interest_rate": Decimal("12"),
            "commission_rate": Decimal("0"),
            "extension_period": 3,
            "extension_period_unit": "months",
            "tds_flag": False,
        }]
        results = InterestCalculator.calculate_both_orchestrator(records)
        assert results[0]["tds_amount"] == Decimal("0.00")
        assert results[0]["chq_amount"] == Decimal("300.00")

    def test_string_unit_conversion(self):
        """Verify string units are converted to enum."""
        records = [{
            "amount": 10000,
            "interest_rate": "12",
            "commission_rate": "0",
            "extension_period": 3,
            "extension_period_unit": "months",
            "tds_flag": False,
        }]
        results = InterestCalculator.calculate_both_orchestrator(records)
        assert results[0]["interest_amount"] == Decimal("300.00")


class TestDailySplitFollowsTheSameRule:
    def test_commission_uses_the_day_rule_with_the_commission_rate(self):
        records = [{
            "amount": 100000,
            "interest_rate": Decimal("12"),
            "commission_rate": Decimal("6"),
            "extension_period": 45,
            "extension_period_unit": ExtensionPeriodUnit.DAYS,
            "tds_flag": True,
        }]
        r = InterestCalculator.calculate_both_orchestrator(records)[0]
        assert r["interest_amount"] == Decimal("1500.00")  # 100000 x 12 x 45 / 36000
        assert r["commission_amount"] == Decimal("750.00")  # 100000 x 6 x 45 / 36000
        assert r["tds_amount"] == Decimal("150.00")  # 10% of the new interest
        assert r["chq_amount"] == Decimal("1350.00")  # interest less TDS

    def test_monthly_results_are_unchanged(self):
        records = [{
            "amount": 100000,
            "interest_rate": Decimal("12"),
            "commission_rate": Decimal("6"),
            "extension_period": 3,
            "extension_period_unit": ExtensionPeriodUnit.MONTHS,
            "tds_flag": True,
        }]
        r = InterestCalculator.calculate_both_orchestrator(records)[0]
        assert r["interest_amount"] == Decimal("3000.00")
        assert r["commission_amount"] == Decimal("1500.00")
        assert r["tds_amount"] == Decimal("300.00")
        assert r["chq_amount"] == Decimal("2700.00")


CASES = json.loads((Path(__file__).parent / "day_formula_cases.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c['amount']}-{c['days']}d")
def test_the_shared_day_cases_hold(case):
    """The same table the web's calcRow is tested against (web/src/lib/money.test.ts)."""
    r = InterestCalculator.calculate_both_orchestrator([{
        "amount": case["amount"],
        "interest_rate": Decimal(case["interest_rate"]),
        "commission_rate": Decimal(case["commission_rate"]),
        "extension_period": case["days"],
        "extension_period_unit": ExtensionPeriodUnit.DAYS,
        "tds_flag": case["tds"],
    }])[0]
    assert str(r["interest_amount"]) == case["interest"]
    assert str(r["commission_amount"]) == case["commission"]
    assert str(r["tds_amount"]) == case["tds_amount"]
    assert str(r["chq_amount"]) == case["cheque"]
