from __future__ import annotations

from datetime import date, timedelta
from typing import Callable

from dateutil.relativedelta import relativedelta

from finhive_app.application.dtos.calculation_dto import (
    CalculationLineDTO,
    CalculationRequestDTO,
    CalculationResultDTO,
    RowOverrideDTO,
)
from finhive_app.application.dtos.security_dto import SecurityFilterDTO
from finhive_app.application.use_cases.securities.get_securities import (
    GetAllDeposits,
    GetAllSecurities,
)
from finhive_app.domain.services.report_figures import balance, work_out
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportList,
)


class CalculateInterest:
    def __init__(self, uow_factory: Callable) -> None:
        self._get_records = {
            ReportList.SECURITIES: GetAllSecurities(uow_factory),
            ReportList.DEPOSITS: GetAllDeposits(uow_factory),
        }

    def execute(self, dto: CalculationRequestDTO) -> CalculationResultDTO:
        # The records of the chosen list, with filters
        securities = self._get_records[dto.list_name].execute(dto.filters)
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

            figures = work_out(
                dto.list_name,
                security.amount,
                interest_rate,
                commission_rate,
                period,
                unit,
                tds_flag,
            )

            # Compute post_extension dates. A deposits report moves no date (Q211).
            post_extension_giving_date = None
            post_extension_due_date = None
            if dto.list_name is ReportList.SECURITIES and security.due_date is not None:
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
                    interest_amount=figures.interest,
                    commission_amount=figures.commission,
                    tds_amount=figures.tds,
                    chq_amount=figures.chq,
                    balance_amount=balance(
                        dto.list_name, figures.interest, figures.commission
                    ),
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
