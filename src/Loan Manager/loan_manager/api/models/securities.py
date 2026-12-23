"""Request and response models of the security read routes (wave 2b, lane R1)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from dateutil.relativedelta import relativedelta
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from loan_manager.application.dtos.security_read_dto import FacetField, SortField
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit, SecurityStatus


class SecuritySummary(BaseModel):
    reference_id: str
    borrower_name: str
    borrower_group: str
    depositor_name: str
    depositor_group: str | None
    amount: int
    giving_date: date
    due_period: int | None
    due_date: date | None
    status: SecurityStatus
    # KCH-121, Q43: the security's version. The detail route also sends it as the `ETag` header.
    row_version: int


class SecurityDetail(SecuritySummary):
    is_active: bool
    created_at: datetime
    updated_at: datetime
    paidoff_pending: bool


class SecuritySearchRequest(BaseModel):
    """The filters of `POST /api/securities/search`. Names and groups are exact matches (lower-cased);
    they travel in this body, never in a URL (decision Q36)."""

    borrower_name: str | None = Field(default=None, max_length=200)
    borrower_group: str | None = Field(default=None, max_length=200)
    depositor_name: str | None = Field(default=None, max_length=200)
    depositor_group: str | None = Field(default=None, max_length=200)
    status: SecurityStatus | None = None
    due_from: date | None = None
    due_to: date | None = None
    giving_from: date | None = None
    giving_to: date | None = None
    due_month: list[Annotated[int, Field(ge=1, le=12)]] | None = Field(default=None, max_length=12)
    sort: SortField = "reference_id"
    order: Literal["asc", "desc"] = "asc"


class FacetsResponse(BaseModel):
    field: FacetField
    kind: Literal["values", "dates"]
    values: list[str | int] | None = None
    years: dict[str, list[int]] | None = None
    has_blank: bool


class LookupEntry(BaseModel):
    value: str
    group: str | None = None  # the borrower or depositor group of a name; None for a group


class LookupResponse(BaseModel):
    field: str
    values: list[LookupEntry]


# ---- writes (wave 3, lane W-L; KCH-118 write half, KCH-124, API-02, API-04) -----------------
#
# Every write body forbids unknown fields (a 422 that never echoes the field's name). Names and
# groups are lower-cased and trimmed at write by the use case (R1.5); the models only bound them.

# A name is one line of text: no C0 control character (U+0000 to U+001F, TAB, LF and CR too).
# One such character in a name made every XLSX export fail (S4). Leading and trailing white space
# is stripped first, so only a control character inside the text is refused.
SecurityText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f]+$"
    ),
]
ReferenceIdText = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}_[0-9]{2}_[0-9]{1,9}$")]
# Whole INR rupees. The cap (one lakh crore) only keeps a typo from becoming a ledger entry.
RupeeAmount = Annotated[StrictInt, Field(ge=0, le=10**12)]
DuePeriodMonths = Annotated[StrictInt, Field(ge=1, le=999)]
# Two decimals at most: the report row keeps `NUMERIC(5, 2)` (see `calculations.Rate`).
RatePercent = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]
BULK_LIMIT = 500  # reference ids in one bulk request
# A date a person could mean. The cap keeps date arithmetic (a due period of 999 months, an
# extension of 3650 months) far from the end of the calendar, where it would fail (N3).
FIRST_DATE, LAST_DATE = date(1900, 1, 1), date(2200, 12, 31)


def _within_calendar(value: date) -> date:
    if not FIRST_DATE <= value <= LAST_DATE:
        raise ValueError("the date is outside 1900 to 2200")
    return value


SecurityDate = Annotated[date, AfterValidator(_within_calendar)]


class _WriteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SecurityCreateRequest(_WriteBody):
    """`POST /api/securities`. Give `due_date`, or `due_period` (months: the due date is the giving
    date plus the period), or neither (the security is then Overdue until a due date is set). Both
    must agree. `depositor_name` is required."""

    borrower_name: SecurityText
    borrower_group: SecurityText
    depositor_name: SecurityText
    depositor_group: SecurityText | None = None
    amount: RupeeAmount
    giving_date: SecurityDate
    due_period: DuePeriodMonths | None = None
    due_date: SecurityDate | None = None

    @field_validator("due_date")
    @classmethod
    def _due_date_agrees_with_the_period(
        cls, due_date: date | None, info: ValidationInfo
    ) -> date | None:
        """R1.2: when a due period and a due date both come, the date is giving date + months."""
        giving, period = info.data.get("giving_date"), info.data.get("due_period")
        if (
            due_date is not None
            and giving is not None
            and period is not None
            and giving + relativedelta(months=period) != due_date
        ):
            raise ValueError("due_date is not giving_date plus due_period")
        return due_date


class SecurityPatchRequest(_WriteBody):
    """`PATCH /api/securities/{reference_id}`: the fields to change. A field left out, or null, is
    left as it is. The reference id is read-only: sending one is a 422. `Paidoff` cannot be
    set here (use `POST .../paid-off`), and `Active` on an overdue security needs a due date in
    the future in the same request."""

    borrower_name: SecurityText | None = None
    borrower_group: SecurityText | None = None
    depositor_name: SecurityText | None = None
    depositor_group: SecurityText | None = None
    amount: RupeeAmount | None = None
    giving_date: SecurityDate | None = None
    due_period: DuePeriodMonths | None = None
    due_date: SecurityDate | None = None
    status: SecurityStatus | None = None

    @model_validator(mode="before")
    @classmethod
    def _reference_id_is_read_only(cls, data: object) -> object:
        # Not a declared field: the reference id is never an input. Any value is refused here
        # (a 422 that names no field and never echoes the value), not ignored.
        if isinstance(data, dict) and "reference_id" in data:
            raise ValueError("reference_id is read-only")
        return data

    @model_validator(mode="after")
    def _something_to_change(self) -> SecurityPatchRequest:
        if all(getattr(self, name) is None for name in type(self).model_fields):
            raise ValueError("the request changes nothing")
        return self


class BulkDeleteRequest(_WriteBody):
    reference_ids: list[ReferenceIdText] = Field(min_length=1, max_length=BULK_LIMIT)

    @field_validator("reference_ids")
    @classmethod
    def _each_once(cls, ids: list[str]) -> list[str]:
        return list(dict.fromkeys(ids))


class ExtendRequest(_WriteBody):
    """`POST /api/securities/extend`. One security or several, the same way (Q74): nothing is extended
    yet, a report goes to the approval queue (202) with each security's interest, commission, TDS and
    cheque amount worked out, and the owner approves it. `interest_rate` is required, and each
    security needs a due date (a security with none cannot be extended in a report)."""

    reference_ids: list[ReferenceIdText] = Field(min_length=1, max_length=BULK_LIMIT)
    extension_period: Annotated[StrictInt, Field(ge=1, le=3650)]
    extension_period_unit: ExtensionPeriodUnit = ExtensionPeriodUnit.MONTHS
    interest_rate: RatePercent
    commission_rate: RatePercent = Decimal("0")
    tds_flag: bool = False

    @field_validator("reference_ids")
    @classmethod
    def _each_once(cls, ids: list[str]) -> list[str]:
        return list(dict.fromkeys(ids))


class PaidOffRequest(_WriteBody):
    paidoff_date: SecurityDate
    interest_rate: RatePercent
    commission_rate: RatePercent = Decimal("0")
    tds_flag: bool = False


class PaidOffResponse(BaseModel):
    """The Daily paid-off report that now waits for the owner (R3.3). `Location` is its URL."""

    report_id: str


# ---- the Deposits list (Q209): the security models above, plus these two ------------------------


class DepositExtendRequest(_WriteBody):
    """`POST /api/deposits/{reference_id}/extend`. Applied at once (there are no Deposits
    approvals yet). `new_due_date` is only for a deposit that has no due date."""

    extension_period: Annotated[StrictInt, Field(ge=1, le=3650)]
    extension_period_unit: ExtensionPeriodUnit = ExtensionPeriodUnit.MONTHS
    new_due_date: SecurityDate | None = None


class MatchesResponse(BaseModel):
    """Reference ids of each list that have a twin in the other. Ids only."""

    securities: list[str]
    deposits: list[str]
