from __future__ import annotations

from dataclasses import dataclass, field

from finhive_app.domain.value_objects.status import ReportList


@dataclass(frozen=True)
class SetupInputs:
    """What a person types before a report, exactly as typed: `commission_rate` is a rate a month
    when `commission_per` says so. No name of a person, no amount and no reference id."""

    mode: str
    interest_rate: str
    commission_rate: str
    commission_per: str  # "month" or "year"
    period: int
    unit: str  # "days" or "months"
    tds: bool


@dataclass(frozen=True)
class ReportSetup:
    """Report inputs saved under a name, to choose again (Q239). Everybody on the ledger shares
    them. The name is free text, so it may hold a client's name: never in a log line."""

    id: int
    list_name: ReportList
    name: str = field(repr=False)
    inputs: SetupInputs
