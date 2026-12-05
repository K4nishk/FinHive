"""Request and response models of the calculator and the report writes (wave 3, lane W-C).

`POST /api/calculations` (R5.3) works out interest, commission, TDS and the cheque amount for the
active loans a filter picks, and writes nothing. `POST /api/reports` (R5.4) sends the loans to
put in a report with the same inputs; the server works the amounts out again from the ledger and
never trusts a figure from the client. `PATCH /api/reports/{id}/records/{record_id}` (R5.7)
changes one pending record. None of these models holds a free-text field that could carry NPI
into an error: the 422 body names a field and a reason, never a value.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from loan_manager.application.dtos.calculation_dto import CalculationLineDTO
from loan_manager.domain.value_objects.status import CalculationMode, ExtensionPeriodUnit

# The same shape the ledger uses (`ReferenceId`): 2026_05_001.
REFERENCE_ID_PATTERN = r"^\d{4}_\d{2}_\d{1,6}$"
ReferenceIdStr = Annotated[str, StringConstraints(pattern=REFERENCE_ID_PATTERN, max_length=16)]
Rate = Annotated[Decimal, Field(ge=0, le=100, max_digits=7, decimal_places=4)]
Period = Annotated[int, Field(ge=1, le=999)]
MAX_ROWS = 2000

# The three modes the form calculates in; Paidoff, Create and Update belong to other flows.
FormMode = Literal["Monthly", "Daily", "Both"]


class Strict(BaseModel):
    """An unknown field is a 422 (the client's mistake), never silently dropped."""

    model_config = ConfigDict(extra="forbid")


class RowOverride(Strict):
    """One loan's own rates, period, unit or TDS flag. A field left out keeps the request's
    value. A unit counts in Both mode only (Monthly and Daily fix the unit)."""

    reference_id: ReferenceIdStr
    extension_period: Period | None = None
    extension_period_unit: ExtensionPeriodUnit | None = None
    interest_rate: Rate | None = None
    commission_rate: Rate | None = None
    tds_flag: bool | None = None


class CalculationFilters(Strict):
    """Which active loans to calculate. Names and groups are exact matches (lower-cased) and
    travel in the body, never in a URL (decision Q36)."""

    borrower_name: str | None = Field(default=None, max_length=200)
    borrower_group: str | None = Field(default=None, max_length=200)
    depositor_name: str | None = Field(default=None, max_length=200)
    depositor_group: str | None = Field(default=None, max_length=200)
    due_month: list[Annotated[int, Field(ge=1, le=12)]] | None = Field(default=None, max_length=12)


class CalculationInputs(Strict):
    """What a calculation and a report share."""

    mode: FormMode
    interest_rate: Rate
    commission_rate: Rate
    extension_period: Period
    # Needed in Both mode; Monthly means months and Daily means days, so it is ignored there.
    extension_period_unit: ExtensionPeriodUnit | None = None
    tds_flag: bool = False

    @model_validator(mode="after")
    def _unit_rules(self) -> CalculationInputs:
        if self.mode == "Both" and self.extension_period_unit is None:
            raise ValueError("Both mode needs extension_period_unit")
        return self

    @property
    def unit(self) -> ExtensionPeriodUnit:
        return self.extension_period_unit or ExtensionPeriodUnit.MONTHS

    @property
    def calculation_mode(self) -> CalculationMode:
        return CalculationMode(self.mode)


def _check_rows(mode: str, rows: list[RowOverride]) -> None:
    ids = [r.reference_id for r in rows]
    if len(set(ids)) != len(ids):
        raise ValueError("a loan may appear once")
    if mode != "Both" and any(r.extension_period_unit is not None for r in rows):
        raise ValueError("a row unit needs Both mode")


class CalculationRequest(CalculationInputs):
    filters: CalculationFilters = Field(default_factory=CalculationFilters)
    overrides: list[RowOverride] = Field(default_factory=list, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def _rows(self) -> CalculationRequest:
        _check_rows(self.mode, self.overrides)
        return self


class CalculationTotals(BaseModel):
    amount: int
    interest: Decimal
    commission: Decimal
    tds: Decimal


class CalculationResponse(BaseModel):
    mode: CalculationMode
    lines: list[CalculationLineDTO]
    totals: CalculationTotals


class GenerateReportRequest(CalculationInputs):
    """The loans to put in the report (each with its own overrides, if any), and the inputs
    that apply to all. The report is Pending until an owner decides (Q45: no submit step)."""

    records: list[RowOverride] = Field(min_length=1, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def _rows(self) -> GenerateReportRequest:
        _check_rows(self.mode, self.records)
        return self


class ReportCreated(BaseModel):
    report_id: str


class RecordPatch(Strict):
    """The fields of one report record an owner or bookkeeper may change in line (R5.7). The
    amounts and the post-extension dates are worked out again."""

    extension_period: Period | None = None
    extension_period_unit: ExtensionPeriodUnit | None = None
    interest_rate: Rate | None = None
    commission_rate: Rate | None = None
    tds_flag: bool | None = None

    @model_validator(mode="after")
    def _something(self) -> RecordPatch:
        if not self.model_fields_set or all(
            getattr(self, name) is None for name in type(self).model_fields
        ):
            raise ValueError("name at least one field to change")
        return self

