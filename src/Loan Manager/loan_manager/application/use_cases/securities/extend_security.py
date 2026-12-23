from __future__ import annotations

from datetime import datetime
from typing import Callable

from loan_manager.application.dtos.security_dto import ExtendSecurityDTO, SecurityDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.security_dates import add_to_date, check_within_range
from loan_manager.application.security_errors import (
    NewDueDateNotAllowed,
    NewDueDateRequired,
    SecurityNotActive,
    SecurityNotFound,
)
from loan_manager.domain.events.security_events import SecurityExtended
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.status import ExtensionPeriodUnit


class ExtendSecurity:
    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._uow_factory = uow_factory
        self._event_bus = event_bus
        self._clock = clock or SystemClock()

    def execute(
        self,
        reference_id: str,
        dto: ExtendSecurityDTO,
        expected_version: int | None = None,
        *,
        strict: bool = False,
    ) -> SecurityDTO:
        """Extend one security, applied at once. `expected_version` (Q43): a stale one raises
        `StaleVersionError`, nothing written. `strict` is the API's call (R4.4): an archived security
        and a `new_due_date` for a security that already has a due date are refused, where the
        desktop keeps its old behaviour (it ignores the date)."""
        today = self._clock.today()

        with self._uow_factory() as uow:
            security = uow.securities.get_by_reference_id(reference_id)
            if security is None:
                raise SecurityNotFound(reference_id)
            if expected_version is not None and security.row_version != expected_version:
                raise StaleVersionError(security.row_version)
            if strict and not security.is_active:
                raise SecurityNotActive(reference_id)
            if strict and security.due_date is not None and dto.new_due_date is not None:
                raise NewDueDateNotAllowed()

            unit = ExtensionPeriodUnit(dto.extension_period_unit)

            if security.due_date is not None:
                new_giving_date = security.due_date
                new_due_date = add_to_date(security.due_date, dto.extension_period, unit)
            else:
                # No-due-date case
                new_giving_date = today
                if dto.new_due_date is None:
                    raise NewDueDateRequired()
                new_due_date = dto.new_due_date

            if strict:
                check_within_range(new_due_date)

            security.giving_date = new_giving_date
            security.due_date = new_due_date
            security.status = StatusEngine.compute(new_giving_date, new_due_date, today)
            security.updated_at = datetime.now()

            # Named only when the caller has a version, so a caller's own repository double
            # that takes just `security` (the desktop's tests) keeps working.
            saved = (
                uow.securities.update(security)
                if expected_version is None
                else uow.securities.update(security, expected_version)
            )
            uow.commit()

        self._event_bus.publish(
            SecurityExtended(
                reference_id=reference_id,
                new_giving_date=new_giving_date,
                new_due_date=new_due_date,
            )
        )

        return SecurityDTO(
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
