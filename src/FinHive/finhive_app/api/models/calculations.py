"""Request and response models of the calculator and the report writes (wave 3, lane W-C).

`POST /api/calculations` (R5.3) works out interest, commission, TDS and the cheque amount for the
active securities a filter picks, and writes nothing. `POST /api/reports` (R5.4) sends the securities to
put in a report with the same inputs; the server works the amounts out again from the ledger and
never trusts a figure from the client. `PATCH /api/reports/{id}/records/{record_id}` (R5.7)
changes one pending record. None of these models holds a free-text field that could carry NPI
into an error: the 422 body names a field and a reason, never a value.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)

from finhive_app.application.dtos.calculation_dto import CalculationLineDTO
from finhive_app.domain.value_objects.reference_id import DEPOSIT_REFERENCE_PREFIX
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportList,
)

# The same shapes the ledger uses (`ReferenceId`): 2026_05_001, and D2026_05_1 for a deposit.
REFERENCE_ID_PATTERN = rf"^{DEPOSIT_REFERENCE_PREFIX}?\d{{4}}_\d{{2}}_\d{{1,6}}$"
ReferenceIdStr = Annotated[str, StringConstraints(pattern=REFERENCE_ID_PATTERN, max_length=16)]
# Two decimals at most, because the report row keeps a rate in `NUMERIC(5, 2)` while its amounts are
# worked out at the rate as sent: a third decimal would leave a row whose rate and amounts disagree
# (lane RATE review S2), so the API refuses it instead of rounding it away.
Rate = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]
# The rates a Modify save may send: two decimals at most, because the ledger stores a rate in
# `NUMERIC(5, 2)` (a third decimal would be rounded away silently). Q113.
SplitRate = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]
# A row's interest rate in Modify: up to the largest total a row can hold (two rates of 100 each),
# so a value above the row's own total is 422 `rate_out_of_range`, not `validation_failed`.
InterestRate = Annotated[Decimal, Field(ge=0, le=200, max_digits=5, decimal_places=2)]
Period = Annotated[int, Field(ge=1, le=999)]
# A row of a pending report may also say 0: "Same day" (Q67). A report is never CREATED with 0.
RowPeriod = Annotated[int, Field(ge=0, le=999)]
MAX_ROWS = 2000

# The three modes the form calculates in; Paidoff, Create and Update belong to other flows.
FormMode = Literal["Monthly", "Daily", "Both"]


class Strict(BaseModel):
    """An unknown field is a 422 (the client's mistake), never silently dropped."""

    model_config = ConfigDict(extra="forbid")


class RowOverride(Strict):
    """One security's own rates, period, unit or TDS flag. A field left out keeps the request's
    value. A unit counts in Both mode only (Monthly and Daily fix the unit)."""

    reference_id: ReferenceIdStr
    extension_period: Period | None = None
    extension_period_unit: ExtensionPeriodUnit | None = None
    interest_rate: Rate | None = None
    commission_rate: Rate | None = None
    tds_flag: bool | None = None


class CalculationFilters(Strict):
    """Which active securities to calculate. Names and groups are exact matches (lower-cased) and
    travel in the body, never in a URL (decision Q36)."""

    borrower_name: str | None = Field(default=None, max_length=200)
    borrower_group: str | None = Field(default=None, max_length=200)
    depositor_name: str | None = Field(default=None, max_length=200)
    depositor_group: str | None = Field(default=None, max_length=200)
    due_month: list[Annotated[int, Field(ge=1, le=12)]] | None = Field(default=None, max_length=12)


class CalculationInputs(Strict):
    """What a calculation and a report share. `list_name` says which list the rows come from; it
    decides the sums too (`domain/services/report_figures.py`)."""

    list_name: ReportList = ReportList.SECURITIES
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
        raise ValueError("a security may appear once")
    if mode != "Both" and any(r.extension_period_unit is not None for r in rows):
        raise ValueError("a row unit needs Both mode")


class CalculationRequest(CalculationInputs):
    filters: CalculationFilters = Field(default_factory=CalculationFilters)
    # The rows a person ticked. With filters too, a row must match both.
    reference_ids: list[ReferenceIdStr] | None = Field(
        default=None, min_length=1, max_length=MAX_ROWS
    )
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
    """The securities to put in the report (each with its own overrides, if any), and the inputs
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

    extension_period: RowPeriod | None = None
    extension_period_unit: ExtensionPeriodUnit | None = None
    # Q113: a report has one total rate, so the commission rate is not edited on its own. A new
    # `interest_rate` moves the split and the commission follows (as in the Modify save).
    interest_rate: InterestRate | None = None
    tds_flag: bool | None = None

    @model_validator(mode="after")
    def _something(self) -> RecordPatch:
        if not self.model_fields_set or all(
            getattr(self, name) is None for name in type(self).model_fields
        ):
            raise ValueError("name at least one field to change")
        return self


class RecordSaveRow(Strict):
    """One row of a Modify save: Period, Unit and TDS, all three, as the row should read after
    the save, and optionally the row's Interest % (Q113, which reverses Q78's lock). Period is 0
    to 999 when it changes; a row may be sent back with the period it already has.

    A report has ONE total rate (interest + commission), fixed when it was made. `interest_rate`
    moves the row's split of it: the server sets the commission rate to the row's current total
    less the new interest rate, and answers 422 `rate_out_of_range` when the interest rate is
    below 0 or above that total. `commission_rate` is accepted only together with `interest_rate`
    and only when it equals the total less the interest (else 422 `rate_split_mismatch`); it is
    never a way to change the total. Rates have at most two decimals, as the ledger stores them.
    Strict types, so `"yes"` and `1` do not tick TDS and `3.0` is not a period."""

    record_id: Annotated[StrictInt, Field(ge=1, le=2_147_483_647)]
    # Any whole number up to the database's: a row may be sent back with the period it holds now,
    # even outside 0 to 999 (N3). A row CHANGED to such a period is a 422 (the use case).
    extension_period: Annotated[StrictInt, Field(ge=-2_147_483_648, le=2_147_483_647)]
    extension_period_unit: ExtensionPeriodUnit
    tds_flag: StrictBool
    interest_rate: InterestRate | None = None
    commission_rate: SplitRate | None = None

    @model_validator(mode="after")
    def _commission_follows_interest(self) -> RecordSaveRow:
        if self.commission_rate is not None and self.interest_rate is None:
            raise ValueError("a commission rate follows the interest rate: send both or neither")
        return self


class RecordsSave(Strict):
    """`PUT /api/reports/{report_id}/records`: the rows of a pending report to change, saved
    together, all or none (Q69). A row may be sent once."""

    rows: list[RecordSaveRow] = Field(min_length=1, max_length=MAX_ROWS)

    @model_validator(mode="after")
    def _each_row_once(self) -> RecordsSave:
        ids = [row.record_id for row in self.rows]
        if len(set(ids)) != len(ids):
            raise ValueError("a row may appear once")
        return self
