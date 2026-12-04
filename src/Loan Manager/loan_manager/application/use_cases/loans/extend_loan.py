from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from dateutil.relativedelta import relativedelta

from loan_manager.application.dtos.loan_dto import ExtendLoanDTO, LoanDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.loan_errors import (
    LoanNotActive,
    LoanNotFound,
    NewDueDateNotAllowed,
    NewDueDateRequired,
)
from loan_manager.domain.events.loan_events import LoanExtended
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit


class ExtendLoan:
    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._uow_factory = uow_factory
        self._event_bus = event_bus
        self._clock = clock or SystemClock()

    def execute(
        self,
        reference_id: str,
        dto: ExtendLoanDTO,
        expected_version: int | None = None,
        *,
        strict: bool = False,
    ) -> LoanDTO:
        """Extend one loan, applied at once. `expected_version` (Q43): a stale one raises
        `StaleVersionError`, nothing written. `strict` is the API's call (R4.4): an archived loan
        and a `new_due_date` for a loan that already has a due date are refused, where the
        desktop keeps its old behaviour (it ignores the date)."""
        today = self._clock.today()

        with self._uow_factory() as uow:
            loan = uow.loans.get_by_reference_id(reference_id)
            if loan is None:
                raise LoanNotFound(reference_id)
            if expected_version is not None and loan.row_version != expected_version:
                raise StaleVersionError(loan.row_version)
            if strict and not loan.is_active:
                raise LoanNotActive(reference_id)
            if strict and loan.due_date is not None and dto.new_due_date is not None:
                raise NewDueDateNotAllowed()

            unit = ExtensionPeriodUnit(dto.extension_period_unit)

            if loan.due_date is not None:
                new_giving_date = loan.due_date
                if unit == ExtensionPeriodUnit.MONTHS:
                    new_due_date = loan.due_date + relativedelta(months=dto.extension_period)
                else:
                    new_due_date = loan.due_date + timedelta(days=dto.extension_period)
            else:
                # No-due-date case
                new_giving_date = today
                if dto.new_due_date is None:
                    raise NewDueDateRequired()
                new_due_date = dto.new_due_date

            loan.giving_date = new_giving_date
            loan.due_date = new_due_date
            loan.status = StatusEngine.compute(new_giving_date, new_due_date, today)
            loan.updated_at = datetime.now()

            # Named only when the caller has a version, so a caller's own repository double
            # that takes just `loan` (the desktop's tests) keeps working.
            saved = (
                uow.loans.update(loan)
                if expected_version is None
                else uow.loans.update(loan, expected_version)
            )
            uow.commit()

        self._event_bus.publish(
            LoanExtended(
                reference_id=reference_id,
                new_giving_date=new_giving_date,
                new_due_date=new_due_date,
            )
        )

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
