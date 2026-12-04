from __future__ import annotations

from collections.abc import Callable

from loan_manager.application.dtos.loan_read_dto import LoanDetailDTO
from loan_manager.domain.value_objects.status import CalculationMode


class GetLoan:
    """One loan by reference id, active or not, with `paidoff_pending` (R3.4): a Paidoff
    report for it is waiting. None when there is no such loan."""

    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self, reference_id: str) -> LoanDetailDTO | None:
        with self._uow_factory() as uow:
            loan = uow.loans.get_by_reference_id(reference_id)
            if loan is None:
                return None
            pending = any(
                report.report_mode == CalculationMode.PAIDOFF
                and any(rec.reference_id == reference_id for rec in report.records)
                for report in uow.reports.get_all_pending()
            )
        return LoanDetailDTO(
            id=loan.id,
            reference_id=str(loan.reference_id),
            borrower_name=loan.borrower_name,
            borrower_group=loan.borrower_group,
            depositor_name=loan.depositor_name,
            depositor_group=loan.depositor_group,
            amount=int(loan.amount),
            giving_date=loan.giving_date,
            due_period=loan.due_period,
            due_date=loan.due_date,
            status=loan.status,
            is_active=loan.is_active,
            created_at=loan.created_at,
            updated_at=loan.updated_at,
            row_version=loan.row_version,
            paidoff_pending=pending,
        )
