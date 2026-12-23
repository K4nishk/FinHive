from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Callable

from dateutil.relativedelta import relativedelta

from loan_manager.application.dtos.calculation_dto import (
    CalculationLineDTO,
    CalculationRequestDTO,
    CalculationResultDTO,
    RowOverrideDTO,
)
from loan_manager.application.dtos.security_dto import SecurityFilterDTO
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.value_objects.status import CalculationMode, ExtensionPeriodUnit


class CalculateInterest:
    def __init__(self, uow_factory: Callable) -> None:
        self._get_securities = GetAllSecurities(uow_factory)

    def execute(self, dto: CalculationRequestDTO) -> CalculationResultDTO:
        # Get securities with filters
        securities = self._get_securities.execute(dto.filters)
        if dto.reference_ids is not None:
            wanted = set(dto.reference_ids)
            securities = [security for security in securities if security.reference_id in wanted]

        # Exclude Paidoff records (is_active=False already excluded by get_all_active)

        lines: list[CalculationLineDTO] = []

        for security in securities:
            row = dto.overrides.get(security.reference_id) or RowOverrideDTO()
            period = (
                row.extension_period
                if row.extension_period is not None
                else dto.extension_period
            )
            interest_rate = (
                row.interest_rate if row.interest_rate is not None else dto.interest_rate
            )
            commission_rate = (
                row.commission_rate if row.commission_rate is not None else dto.commission_rate
            )
            tds_flag = row.tds_flag if row.tds_flag is not None else dto.tds_flag
            # Determine unit per record for Both mode
            if dto.mode == CalculationMode.BOTH:
                unit = row.extension_period_unit or dto.extension_period_unit
            elif dto.mode == CalculationMode.MONTHLY:
                unit = ExtensionPeriodUnit.MONTHS
            elif dto.mode == CalculationMode.DAILY:
                unit = ExtensionPeriodUnit.DAYS
            else:
                unit = dto.extension_period_unit

            interest_amount = InterestCalculator.calculate(
                security.amount, interest_rate, period, unit
            )
            commission_amount = InterestCalculator.calculate(
                security.amount, commission_rate, period, unit
            )
            tds_amount = (
                InterestCalculator.calculate_tds(interest_amount) if tds_flag else Decimal("0.00")
            )
            chq_amount = InterestCalculator.calculate_chq(interest_amount, tds_amount)

            # Compute post_extension dates
            post_extension_giving_date = None
            post_extension_due_date = None
            if security.due_date is not None:
                post_extension_giving_date = security.due_date
                if unit == ExtensionPeriodUnit.MONTHS:
                    post_extension_due_date = security.due_date + relativedelta(months=period)
                else:
                    post_extension_due_date = security.due_date + timedelta(days=period)

            lines.append(
                CalculationLineDTO(
                    reference_id=security.reference_id,
                    borrower_name=security.borrower_name,
                    depositor_name=security.depositor_name,
                    amount=security.amount,
                    giving_date=security.giving_date,
                    due_date=security.due_date,
                    extension_period=period,
                    extension_period_unit=unit,
                    interest_rate=interest_rate,
                    commission_rate=commission_rate,
                    tds_flag=tds_flag,
                    interest_amount=interest_amount,
                    commission_amount=commission_amount,
                    tds_amount=tds_amount,
                    chq_amount=chq_amount,
                    post_extension_giving_date=post_extension_giving_date,
                    post_extension_due_date=post_extension_due_date,
                    depositor_group=security.depositor_group,
                    borrower_group=security.borrower_group,
                    due_period=security.due_period,
                )
            )

        total_amount = sum(line.amount for line in lines)
        total_interest = sum(line.interest_amount for line in lines)
        total_commission = sum(line.commission_amount for line in lines)
        total_tds = sum(line.tds_amount for line in lines)

        return CalculationResultDTO(
            mode=dto.mode,
            lines=lines,
            total_amount=total_amount,
            total_interest=total_interest,
            total_commission=total_commission,
            total_tds=total_tds,
        )
