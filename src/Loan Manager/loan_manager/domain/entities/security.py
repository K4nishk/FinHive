from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus


@dataclass
class Security:
    id: Optional[int]
    reference_id: ReferenceId
    borrower_name: str
    borrower_group: str
    depositor_name: str
    depositor_group: Optional[str]
    amount: Money
    giving_date: date
    due_period: Optional[int]
    due_date: Optional[date]
    status: SecurityStatus
    is_active: bool
    created_at: datetime
    updated_at: datetime
    # Q43 / KCH-121: raised by 1 on every write; the API's ETag. Appended with a default, so
    # every existing construction keeps working (a security not yet stored is at version 1).
    row_version: int = 1

    def is_paidoff(self) -> bool:
        return self.status == SecurityStatus.PAIDOFF

    def ref_id_str(self) -> str:
        return str(self.reference_id)
