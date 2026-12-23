from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel

from finhive_app.application.dtos.security_dto import SecurityFilterDTO
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportList,
)


class RowOverrideDTO(BaseModel):
    """Per-row override of the request's rates, period, unit or TDS flag (R5.3). A field left
    None keeps the request's value."""

    extension_period: Optional[int] = None
    extension_period_unit: Optional[ExtensionPeriodUnit] = None
    interest_rate: Optional[Decimal] = None
    commission_rate: Optional[Decimal] = None
    tds_flag: Optional[bool] = None


class CalculationRequestDTO(BaseModel):
    list_name: ReportList = ReportList.SECURITIES
    mode: CalculationMode
    filters: SecurityFilterDTO
    interest_rate: Decimal
    commission_rate: Decimal
    extension_period: int
    extension_period_unit: ExtensionPeriodUnit
    tds_flag: bool = False
    # Wave 3 (W-C): overrides by reference_id. A unit override counts in Both mode only.
    overrides: dict[str, RowOverrideDTO] = {}
    # Wave 3 (W-C): when set, only these securities are calculated (the rows the user kept).
    reference_ids: Optional[list[str]] = None


class CalculationLineDTO(BaseModel):
    reference_id: str
    borrower_name: str
    depositor_name: str
    amount: int
    giving_date: date
    due_date: Optional[date]
    extension_period: int
    extension_period_unit: ExtensionPeriodUnit
    interest_rate: Decimal
    commission_rate: Decimal
    tds_flag: bool
    interest_amount: Decimal
    commission_amount: Decimal
    tds_amount: Decimal
    chq_amount: Decimal
    balance_amount: Optional[Decimal] = None  # deposits only: Interest - Commission
    post_extension_giving_date: Optional[date]
    post_extension_due_date: Optional[date]
    # Wave 3 (W-C): carried so a report built from the line keeps them.
    depositor_group: Optional[str] = None
    borrower_group: Optional[str] = None
    due_period: Optional[int] = None


class CalculationResultDTO(BaseModel):
    mode: CalculationMode
    lines: list[CalculationLineDTO]
    total_amount: int
    total_interest: Decimal
    total_commission: Decimal
    total_tds: Decimal
