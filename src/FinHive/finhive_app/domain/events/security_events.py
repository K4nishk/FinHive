from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class SecurityCreated:
    reference_id: str


@dataclass(frozen=True)
class SecurityExtended:
    reference_id: str
    new_giving_date: date
    new_due_date: date


@dataclass(frozen=True)
class SecurityPaidOffRequested:
    reference_id: str
    report_id: str


@dataclass(frozen=True)
class SecurityPaidOffApproved:
    reference_id: str
    paidoff_date: date
