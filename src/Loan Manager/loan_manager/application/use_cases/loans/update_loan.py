from __future__ import annotations

from datetime import datetime
from typing import Callable

from loan_manager.application.dtos.loan_dto import LoanUpdateDTO, LoanDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.loan_dates import add_months, check_within_range
from loan_manager.application.loan_errors import (
    DueDateMismatch,
    FutureDueDateRequired,
    LoanNotActive,
    LoanNotFound,
    StatusChangeRefused,
)
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.status import LoanStatus


class UpdateLoan:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._uow_factory = uow_factory
        self._clock = clock or SystemClock()

    def execute(
        self,
        reference_id: str,
        dto: LoanUpdateDTO,
        expected_version: int | None = None,
        *,
        strict: bool = False,
    ) -> LoanDTO:
        """Edit one loan.

        `expected_version` (Q43): a stale one raises `StaleVersionError` and writes nothing.
        `strict` is the API's PATCH (R3.2, R3.6, R4.2); the desktop leaves it off and keeps its
        old behaviour. Strict refuses an archived loan, `Paidoff` as a requested status, `Active`
        unless the loan, as it will be after the edit, has a due date in the future (R3.6), and a
        due period that disagrees with the due date; a due period alone gives the due date.
        """
        with self._uow_factory() as uow:
            loan = uow.loans.get_by_reference_id(reference_id)
            if loan is None:
                raise LoanNotFound(reference_id)
            if expected_version is not None and loan.row_version != expected_version:
                # Before any rule: a client that read an old row is told so first.
                raise StaleVersionError(loan.row_version)
            if strict and not loan.is_active:
                raise LoanNotActive(reference_id)

            recompute_status = False

            if dto.borrower_name is not None:
                loan.borrower_name = dto.borrower_name
            if dto.borrower_group is not None:
                loan.borrower_group = dto.borrower_group
            if dto.depositor_name is not None:
                loan.depositor_name = dto.depositor_name
            if dto.depositor_group is not None:
                loan.depositor_group = dto.depositor_group
            if dto.amount is not None:
                loan.amount = Money(dto.amount)
            if dto.giving_date is not None:
                loan.giving_date = dto.giving_date
                recompute_status = True
            if dto.due_period is not None:
                loan.due_period = dto.due_period
            if dto.due_date is not None:
                loan.due_date = dto.due_date
                recompute_status = True
            if strict:
                self._settle_due_date(loan, dto)
                recompute_status = recompute_status or dto.due_period is not None
            if dto.status is not None:
                loan.status = dto.status

            if recompute_status and dto.status is None:
                loan.status = StatusEngine.compute(
                    loan.giving_date, loan.due_date, self._clock.today()
                )
            if strict and dto.status is not None:
                self._check_status_change(loan, dto.status)

            loan.updated_at = datetime.now()
            # Named only when the caller has a version, so a caller's own repository double
            # that takes just `loan` (the desktop's tests) keeps working.
            saved = (
                uow.loans.update(loan)
                if expected_version is None
                else uow.loans.update(loan, expected_version)
            )
            uow.commit()

        return LoanDTO(
            id=saved.id,
            reference_id=str(saved.reference_id),
            borrower_name=saved.borrower_name,
            borrower_group=saved.borrower_group,
            depositor_name=saved.depositor_name,
            depositor_group=saved.depositor_group,
            amount=int(saved.amount),
            giving_date=saved.giving_date,
            due_period=saved.due_period,
            due_date=saved.due_date,
            status=saved.status,
            is_active=saved.is_active,
            created_at=saved.created_at,
            updated_at=saved.updated_at,
            row_version=saved.row_version,
        )

    @staticmethod
    def _settle_due_date(loan: Loan, dto: LoanUpdateDTO) -> None:
        """R1.2 on an edit: due date = giving date + due period (months)."""
        if dto.due_period is None:
            return
        derived = check_within_range(add_months(loan.giving_date, dto.due_period))
        if dto.due_date is None:
            loan.due_date = derived
        elif dto.due_date != derived:
            raise DueDateMismatch()

    def _check_status_change(self, loan: Loan, requested: LoanStatus) -> None:
        if requested == LoanStatus.PAIDOFF:
            raise StatusChangeRefused()
        # Judged on the loan as it will be after this edit (`loan` holds the new dates). A future
        # giving date must not hide a due date that is past or missing: the engine would say
        # Pending, and the loan would be Active with nothing to be Active until.
        if requested == LoanStatus.ACTIVE and (
            loan.due_date is None or loan.due_date <= self._clock.today()
        ):
            raise FutureDueDateRequired()
