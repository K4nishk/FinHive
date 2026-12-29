from __future__ import annotations

from datetime import datetime
from typing import Callable

from finhive_app.application.dtos.report_dto import GenerateReportDTO, ReportDTO, ReportRecordDTO
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock, SystemClock
from finhive_app.application.interfaces.unit_of_work import IUnitOfWork
from finhive_app.application.write_lock import lock_for_write
from finhive_app.domain.entities.report import Report, ReportRecord
from finhive_app.domain.events.report_events import ReportGenerated
from finhive_app.domain.repositories.report_repository import DuplicateReportIdError
from finhive_app.domain.services.report_expiry import expires_at_for
from finhive_app.domain.services.report_figures import balance
from finhive_app.domain.value_objects.report_id import ReportId
from finhive_app.domain.value_objects.status import ReportStatus

MAX_REPORT_ID_ATTEMPTS = 3


class GenerateReport:
    """Write one pending report. Every report maker goes through here, so the report counter
    is read and written in one place.

    The unit of work takes the write lock before its first read (`IUnitOfWork.lock_for_write`),
    so the report id and anything the caller read to build the report (a security, the pending
    reports) cannot change between the read and the insert. A maker that has reads to do
    passes `execute_locked` a function of the locked unit of work. Where the store has no such
    lock (PostgreSQL's is not run here) two writers can still mint one id: the unique
    `report_id` refuses the second, and the whole request runs again, reads included.
    """

    def __init__(
        self, uow_factory: Callable, event_bus: EventBus, clock: Clock | None = None
    ) -> None:
        self._uow_factory = uow_factory
        self._event_bus = event_bus
        self._clock = clock or SystemClock()

    def execute(self, dto: GenerateReportDTO) -> ReportDTO:
        return self.execute_locked(lambda uow: dto)

    def execute_locked(self, build: Callable[[IUnitOfWork], GenerateReportDTO]) -> ReportDTO:
        """`build(uow)` reads what it needs and returns the report to write; a refusal it
        raises leaves nothing written. It runs again on a report id clash."""
        for attempt in range(MAX_REPORT_ID_ATTEMPTS):
            try:
                return self._write(build, attempt)
            except DuplicateReportIdError:
                if attempt == MAX_REPORT_ID_ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def _write(self, build: Callable[[IUnitOfWork], GenerateReportDTO], attempt: int) -> ReportDTO:
        with self._uow_factory() as uow:
            lock_for_write(uow)
            result = self.stage(uow, build(uow), attempt)
            uow.commit()

        self.announce(result)
        return result

    def announce(self, result: ReportDTO) -> None:
        """Publish `ReportGenerated`: only after the unit of work that staged it has committed."""
        self._event_bus.publish(ReportGenerated(report_id=result.report_id))

    def stage(self, uow: IUnitOfWork, dto: GenerateReportDTO, attempt: int = 0) -> ReportDTO:
        """Write the report on an ALREADY-OPEN unit of work: mint its id, save it and move the
        counter. It does not commit and does not publish (call `announce` after the commit), so
        a caller that writes other rows in the same transaction (the import commit, which adds
        new securities and queues the replacements together) stays atomic. The caller holds the
        write lock; `attempt` walks past an id a rival took on a store with no such lock."""
        now = datetime.now()
        date_str = now.strftime("%Y%m%d")

        last_order = uow.report_meta.get_last_order(date_str)
        # `attempt` walks past an id a rival took when this store's counter lags it.
        new_order = (1 if last_order is None else last_order + 1) + attempt
        report_id = ReportId.build(date_str, new_order)

        records = [
            ReportRecord(
                id=None,
                report_id=str(report_id),
                reference_id=rec.reference_id,
                borrower_name=rec.borrower_name,
                depositor_name=rec.depositor_name,
                depositor_group=rec.depositor_group,
                amount=rec.amount,
                giving_date=rec.giving_date,
                due_date=rec.due_date,
                extension_period=rec.extension_period,
                extension_period_unit=rec.extension_period_unit,
                interest_rate=rec.interest_rate,
                commission_rate=rec.commission_rate,
                tds_flag=rec.tds_flag,
                interest_amount=rec.interest_amount,
                commission_amount=rec.commission_amount,
                tds_amount=rec.tds_amount,
                chq_amount=rec.chq_amount,
                post_extension_giving_date=rec.post_extension_giving_date,
                post_extension_due_date=rec.post_extension_due_date,
                paidoff_date=rec.paidoff_date,
                borrower_group=rec.borrower_group,
                due_period=rec.due_period,
            )
            for rec in dto.records
        ]

        report = Report(
            id=None,
            report_id=report_id,
            report_mode=dto.mode,
            list_name=dto.list_name,
            status=ReportStatus.PENDING,
            records=records,
            created_at=now,
            updated_at=now,
            actor=dto.actor,
            user_request=dto.user_request,
            turn_id=dto.turn_id,
            # Q121: a pending report deletes itself 3 calendar months after it was made. A
            # Modify does not move this (it never saves the report again).
            expires_at=expires_at_for(ReportStatus.PENDING, self._clock.now()),
        )

        saved = uow.reports.save(report)
        uow.report_meta.set_last_order(date_str, new_order)

        return ReportDTO(
            id=saved.id,
            report_id=str(saved.report_id),
            report_mode=saved.report_mode,
            list_name=saved.list_name,
            status=saved.status,
            records=[
                ReportRecordDTO(
                    id=r.id,
                    report_id=r.report_id,
                    reference_id=r.reference_id,
                    borrower_name=r.borrower_name,
                    depositor_name=r.depositor_name,
                    depositor_group=r.depositor_group,
                    amount=r.amount,
                    giving_date=r.giving_date,
                    due_date=r.due_date,
                    extension_period=r.extension_period,
                    extension_period_unit=r.extension_period_unit,
                    interest_rate=r.interest_rate,
                    commission_rate=r.commission_rate,
                    tds_flag=r.tds_flag,
                    interest_amount=r.interest_amount,
                    commission_amount=r.commission_amount,
                    tds_amount=r.tds_amount,
                    chq_amount=r.chq_amount,
                    post_extension_giving_date=r.post_extension_giving_date,
                    post_extension_due_date=r.post_extension_due_date,
                    paidoff_date=r.paidoff_date,
                    borrower_group=r.borrower_group,
                    due_period=r.due_period,
                    balance_amount=balance(
                        saved.list_name, r.interest_amount, r.commission_amount
                    ),
                )
                for r in saved.records
            ],
            created_at=saved.created_at,
            updated_at=saved.updated_at,
            actor=saved.actor,
            user_request=saved.user_request,
            turn_id=saved.turn_id,
        )
