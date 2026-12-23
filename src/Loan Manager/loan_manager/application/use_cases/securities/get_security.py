from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.dtos.security_read_dto import SecurityDetailDTO
from loan_manager.domain.value_objects.status import CalculationMode


class GetSecurity:
    """One security by reference id, active or not, with `paidoff_pending` (R3.4): a Paidoff
    report for it is waiting. None when there is no such security."""

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, reference_id: str) -> SecurityDetailDTO | None:
        with self._uow_factory() as uow:
            security = uow.securities.get_by_reference_id(reference_id)
            if security is None:
                return None
            pending = any(
                report.report_mode == CalculationMode.PAIDOFF
                and any(rec.reference_id == reference_id for rec in report.records)
                for report in uow.reports.get_all_pending()
            )
        return SecurityDetailDTO(
            id=security.id,
            reference_id=str(security.reference_id),
            borrower_name=security.borrower_name,
            borrower_group=security.borrower_group,
            depositor_name=security.depositor_name,
            depositor_group=security.depositor_group,
            amount=int(security.amount),
            giving_date=security.giving_date,
            due_period=security.due_period,
            due_date=security.due_date,
            status=security.status,
            is_active=security.is_active,
            created_at=security.created_at,
            updated_at=security.updated_at,
            row_version=security.row_version,
            paidoff_pending=pending,
        )
