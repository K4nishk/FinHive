from __future__ import annotations

from datetime import datetime
from typing import Callable

from loan_manager.application.dtos.security_dto import SecurityCreateDTO, SecurityDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import Clock, SystemClock
from loan_manager.application.interfaces.spreadsheet import (
    MAX_MINT_ATTEMPTS,
    DuplicateReferenceIdError,
)
from loan_manager.application.interfaces.unit_of_work import IUnitOfWork
from loan_manager.application.write_lock import lock_for_write
from loan_manager.domain.entities.security import Security
from loan_manager.domain.errors import ReferenceIdUnavailableError
from loan_manager.domain.events.security_events import SecurityCreated
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.money import Money


class CreateSecurity:
    def __init__(
        self,
        uow_factory: Callable,
        ref_id_service: ReferenceIdService,
        event_bus: EventBus,
        clock: Clock | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._ref_id_service = ref_id_service
        self._event_bus = event_bus
        self._clock = clock or SystemClock()

    def stage(self, uow: IUnitOfWork, dto: SecurityCreateDTO) -> Security:
        """Build, mint a reference_id for, and save one security within an
        ALREADY-OPEN unit of work. Does not commit and does not publish
        `SecurityCreated` -- extracted (KCH-242) so `ApproveReport`'s CREATE
        branch can stage several new securities on its own single `uow` and
        commit them all atomically in one transaction, publishing per security
        only after that commit succeeds. `execute()` below is the original,
        unchanged single-security behaviour built on top of this.
        """
        today = self._clock.today()
        year, month = today.year, today.month
        year_month_key = self._ref_id_service.year_month_key(year, month)

        status = StatusEngine.compute(dto.giving_date, dto.due_date, today)
        now = datetime.now()

        # Skip-ahead (KCH-242 review, blocker): a `security_meta` counter that
        # lagged behind an import carrying its own explicit reference_ids
        # (ImportSecurities advances it since the 2026-11 import fix, but ledgers
        # written before that can still lag) would otherwise mint a ref that
        # already names a real security. Walk forward past every ref that exists --
        # active OR inactive/paid-off, since a paid-off security stays in
        # `securities` with is_active=False until archival and its ref must never
        # be reused either -- so this always lands on the first genuinely
        # free reference_id, and the counter persisted below never regresses.
        #
        # Two writers can still pick the same free id at once. `add` only
        # inserts, so the unique reference_id makes it raise
        # DuplicateReferenceIdError for the loser (#83), who mints the next
        # free id and tries again. The loser never overwrites the winner.
        for attempt in range(MAX_MINT_ATTEMPTS):
            last_order = uow.security_meta.get_last_order(year_month_key)
            order = 1 if last_order is None else last_order + 1
            reference_id = self._ref_id_service.build(year, month, order)
            while uow.securities.get_by_reference_id(str(reference_id)) is not None:
                order += 1
                reference_id = self._ref_id_service.build(year, month, order)

            security = Security(
                id=None,
                reference_id=reference_id,
                borrower_name=dto.borrower_name,
                borrower_group=dto.borrower_group,
                depositor_name=dto.depositor_name,
                depositor_group=dto.depositor_group,
                amount=Money(dto.amount),
                giving_date=dto.giving_date,
                due_period=dto.due_period,
                due_date=dto.due_date,
                status=status,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            try:
                saved = uow.securities.add(security)
            except DuplicateReferenceIdError:
                if attempt == MAX_MINT_ATTEMPTS - 1:
                    raise ReferenceIdUnavailableError(MAX_MINT_ATTEMPTS) from None
                # Move the counter past the lost id so the next try starts after it.
                uow.security_meta.raise_last_order(year_month_key, order)
                continue
            uow.security_meta.raise_last_order(year_month_key, order)
            return saved
        raise AssertionError("unreachable")  # pragma: no cover

    def execute(self, dto: SecurityCreateDTO) -> SecurityDTO:
        with self._uow_factory() as uow:
            # The counter is read and the free id walked to: a delete (which holds its id in
            # the counter) must not run in between, so the write lock comes first (R4.1).
            lock_for_write(uow)
            saved = self.stage(uow, dto)
            uow.commit()

        self._event_bus.publish(SecurityCreated(reference_id=str(saved.reference_id)))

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
