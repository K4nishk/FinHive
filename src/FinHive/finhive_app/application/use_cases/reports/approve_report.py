from __future__ import annotations

from datetime import datetime
from typing import Callable

from finhive_app.application.deposit_list import DepositListUnitOfWork
from finhive_app.application.dtos.report_dto import ApprovalResultDTO
from finhive_app.application.dtos.security_dto import SecurityCreateDTO
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock, SystemClock
from finhive_app.application.use_cases.reports.get_reports import SAME_DAY
from finhive_app.application.use_cases.securities.create_security import CreateSecurity
from finhive_app.application.use_cases.securities.delete_security import hold_reference_id
from finhive_app.domain.entities.report import ReportRecord
from finhive_app.domain.events.report_events import ReportApproved
from finhive_app.domain.events.security_events import SecurityCreated
from finhive_app.domain.repositories.report_repository import ReportGoneError
from finhive_app.domain.services.reference_id_service import (
    DepositReferenceIdService,
    ReferenceIdService,
)
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.status import CalculationMode, ReportList, ReportStatus
from finhive_app.infrastructure.recovery.backup_service import BackupService
from finhive_app.infrastructure.recovery.recovery_service import RecoveryService


def writes_security_dates(rec: ReportRecord) -> bool:
    """True when approving a Monthly, Daily or Both record changes its security's dates and status.

    A record with no new dates never did. A SAME-DAY record (period 0, Q67, Q68, Q79) is a record
    only: the payment arrived the day the report was made, so the security keeps its dates and its
    status, and approval would otherwise make the security Overdue (its new giving date would be its
    due date). `UndoApprovedReport` uses this same test, so a revert leaves such a security alone
    too."""
    return bool(
        rec.post_extension_giving_date
        and rec.post_extension_due_date
        and rec.extension_period != SAME_DAY
    )


def record_to_security_create_dto(rec: ReportRecord) -> SecurityCreateDTO:
    """CREATE row -> SecurityCreateDTO (KCH-244 extraction, behaviour unchanged).

    Module-level so UndoApprovedReport can rebuild the SAME DTO -- including
    `derive_due_date`'s giving_date+due_period derivation -- to compare
    against the minted security's current due_date without a false conflict when
    `post_extension_due_date` itself is None (KCH-244 plan wrinkle: a
    due_period-only CREATE record).
    """
    return SecurityCreateDTO(
        borrower_name=rec.borrower_name,
        borrower_group=rec.borrower_group,
        depositor_name=rec.depositor_name,
        depositor_group=rec.depositor_group,
        amount=rec.amount,
        giving_date=rec.post_extension_giving_date,
        due_period=rec.due_period,
        due_date=rec.post_extension_due_date,
    )


class ApproveReport:
    def __init__(
        self,
        uow_factory: Callable,
        recovery_service: RecoveryService,
        backup_service: BackupService,
        event_bus: EventBus,
        clock: Clock | None = None,
        ref_id_service: ReferenceIdService | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._recovery_service = recovery_service
        self._backup_service = backup_service
        self._event_bus = event_bus
        self._clock = clock or SystemClock()
        # Reused only for its `stage()` -- CREATE-mode approval (KCH-242)
        # mints and saves each new security on THIS use case's own `uow`, in the
        # same transaction as `mark_approved`, rather than reimplementing
        # reference-id minting here (Ponytail rung 2). `execute()` is never
        # called on this instance: `stage()` alone means no second commit
        # and no premature `SecurityCreated` publish before the report itself is
        # durably approved.
        self._create_security = CreateSecurity(
            uow_factory, ref_id_service or ReferenceIdService(), event_bus, clock=self._clock
        )
        # The same for a deposit that Ask FinHive proposed (Q220): its own ids, and its own list.
        self._create_deposit = CreateSecurity(
            uow_factory, DepositReferenceIdService(), event_bus, clock=self._clock
        )

    def execute(self, report_id: str, force: bool = False) -> ApprovalResultDTO:
        created_security_ref_ids: list[str] = []

        with self._uow_factory() as uow:
            report = uow.reports.get_by_report_id(report_id)
            if report is None:
                raise ValueError(f"Report not found: {report_id}")

            # Idempotency guard (KCH-242 review, MAJOR): only a PENDING
            # report may be approved. Without this, re-invoking execute() on
            # a report already moved to Approved -- a double-click, a retry
            # after a UI timeout that actually succeeded -- re-runs the
            # CREATE branch below and mints a second, duplicate security per
            # record; the other modes would similarly re-apply their bulk
            # updates. Reported the same way as duplicate/deleted refs
            # (`success=False` DTO), not an exception, since this is a
            # reachable double-submit, not a programmer error.
            if report.status != ReportStatus.PENDING:
                return ApprovalResultDTO(
                    success=False,
                    duplicate_ref_ids=[],
                    deleted_ref_ids=[],
                    requires_confirmation=False,
                )

            # None-filtered (KCH-242): a CREATE-mode record has no
            # reference_id yet (Report.__post_init__ requires it stay None
            # while Pending), so it must never be treated as one for the
            # duplicate/deleted checks below. This is also what "skips" those
            # checks for a CREATE report without a separate branch: an
            # all-None record set makes report_ref_ids empty, so `duplicates`
            # and `deleted` come out empty too.
            report_ref_ids = {
                r.reference_id for r in report.records if r.reference_id is not None
            }

            # Check for duplicate ref_ids in OTHER pending reports
            all_pending = uow.reports.get_all_pending()
            other_pending_refs: set[str] = set()
            for other in all_pending:
                if str(other.report_id) != report_id:
                    for rec in other.records:
                        if rec.reference_id is not None:
                            other_pending_refs.add(rec.reference_id)

            duplicates = report_ref_ids & other_pending_refs

            # Check for deleted securities (ref_ids in report that no longer exist).
            # Cache each fetched security so the else-branch below can reuse it
            # for its current status instead of re-querying.
            # A deposits report reads and writes the Deposits list only. A plain interest report
            # moves no date (Q211): unlike an extend report, its rows carry no new dates.
            of_deposits = report.list_name is ReportList.DEPOSITS
            records = uow.deposits if of_deposits else uow.securities
            securities_by_ref_id = {}
            for ref_id in report_ref_ids:
                security = records.get_by_reference_id(ref_id)
                if security is not None:
                    securities_by_ref_id[ref_id] = security
            existing_ref_ids = set(securities_by_ref_id)
            deleted = report_ref_ids - existing_ref_ids

            # Review cycle 2, MAJOR-1 (ORCHESTRATOR RULING, replacing cycle
            # 1's fold into `deleted`): an UPDATE-mode record whose security
            # still exists but was made inactive (paid off/archived) since
            # the proposal was made is refused REGARDLESS of `force` --
            # kept in its OWN field, never `deleted_ref_ids`, so the UI's
            # duplicate/deleted "proceed anyway?" prompt (which force
            # exists to answer) never covers it, and the reason shown can
            # say "paid off" rather than the wrong "deleted". EXTEND/
            # PAIDOFF/CREATE modes are untouched -- this check is gated on
            # UPDATE alone, and cycle 1's own `report_ref_ids` emptiness
            # already keeps CREATE out of it.
            inactive_update: set[str] = set()
            # REPLACE (an import row that replaces a security, W-I) is refused the same way: an
            # archived security is never brought back by an approval.
            if report.report_mode in (CalculationMode.UPDATE, CalculationMode.REPLACE):
                inactive_update = {
                    ref_id
                    for ref_id, security in securities_by_ref_id.items()
                    if not security.is_active
                }

            if inactive_update:
                return ApprovalResultDTO(
                    success=False,
                    duplicate_ref_ids=sorted(duplicates),
                    deleted_ref_ids=sorted(deleted),
                    inactive_ref_ids=sorted(inactive_update),
                    requires_confirmation=False,
                )

            if (duplicates or deleted) and not force:
                return ApprovalResultDTO(
                    success=False,
                    duplicate_ref_ids=sorted(duplicates),
                    deleted_ref_ids=sorted(deleted),
                    requires_confirmation=True,
                )

            # Proceed with approval
            self._recovery_service.write(
                "approve_report",
                {"report_id": report_id, "ref_ids": sorted(report_ref_ids)},
            )

            try:
                self._backup_service.create_backup()
            except Exception:
                pass  # Best-effort backup; don't block approval

            if report.report_mode == CalculationMode.CREATE:
                # Every record proposes a brand-new borrower: stage (mint a
                # reference_id for, and save) a security per record on THIS
                # uow/transaction, then attach that reference_id back onto
                # the record it came from. A SecurityCreateDTO failing to
                # validate (e.g. a corrupted negative amount) raises here,
                # before `mark_approved`/`commit` -- the `with` block's
                # `__exit__` rolls the whole transaction back, so a bad
                # record loses every security staged before it too, not just
                # itself. CREATE row convention: pre-state is NULL, the
                # proposed values live in post_extension_giving_date/
                # post_extension_due_date.
                create = self._create_deposit if of_deposits else self._create_security
                target = DepositListUnitOfWork(uow) if of_deposits else uow
                for rec in report.records:
                    security_dto = record_to_security_create_dto(rec)
                    security = create.stage(target, security_dto)
                    uow.reports.assign_reference_id(rec.id, str(security.reference_id))
                    created_security_ref_ids.append(str(security.reference_id))
            elif report.report_mode == CalculationMode.PAIDOFF:
                for rec in report.records:
                    if rec.reference_id in deleted:
                        continue  # Skip missing securities
                    security = records.get_by_reference_id(rec.reference_id)
                    if (
                        security and security.is_active
                    ):  # an archived security is not archived twice
                        if not of_deposits:  # deposits have no history table
                            uow.history.archive(security, rec.paidoff_date)
                        records.set_inactive(rec.reference_id)
            elif report.report_mode == CalculationMode.UPDATE:
                # Field-edit proposal (KCH-243, agent update_security): apply the
                # proposed borrower_name/depositor_name/amount onto the
                # existing security. Groups, dates and status are read-only in
                # this mode -- update_security's args only ever CHECK groups
                # (GROUP_MISMATCH), never change them, and there is no
                # date/status field on the proposal to apply here. Without
                # this branch the record would fall into the `else` below,
                # whose `if rec.post_extension_giving_date and
                # rec.post_extension_due_date` guard is always False for an
                # UPDATE record (both are None -- see propose_update.py), so
                # approval would silently do nothing (the same silent-skip
                # shape calculate_interest.py already guards against for
                # deleted securities, here for an entire report mode instead).
                for rec in report.records:
                    if rec.reference_id in deleted:
                        continue
                    # No `is None`/`is_active` check here (review cycle 2,
                    # MINOR-4: removed as dead code) -- every ref inactive
                    # since the proposal was made already triggered the
                    # `inactive_update` refusal above, for the WHOLE
                    # report, before this loop ever runs; every ref left in
                    # `report_ref_ids` and not in `deleted` is therefore
                    # guaranteed to have a live security in `securities_by_ref_id`.
                    security = securities_by_ref_id[rec.reference_id]
                    # Defence in depth (review cycle 1, MAJOR-1): normalise
                    # here too, matching SecurityCreateDTO/SecurityUpdateDTO.
                    # to_lowercase, so this branch can never write a
                    # mixed-case name even if a future caller of
                    # GenerateReport skipped propose_update.py's own
                    # normalisation.
                    security.borrower_name = rec.borrower_name.strip().lower()
                    security.depositor_name = rec.depositor_name.strip().lower()
                    security.amount = Money(rec.amount)
                    security.updated_at = datetime.now()
                    records.update(security)
            elif report.report_mode == CalculationMode.DELETE:
                # Bulk delete (Q33, wave 3 lane W-L): remove every security the report names.
                # A security already gone is in `deleted`: the owner was warned above (or forced),
                # and there is nothing left to remove. The snapshot stays in `report_records`
                # (the report is Approved, not erased). The month's reference-id counter is
                # held at or above each deleted id, so an id is never minted again (R4.1).
                for rec in report.records:
                    if rec.reference_id in deleted:
                        continue
                    uow.securities.delete(rec.reference_id)
                    hold_reference_id(uow, rec.reference_id)
            elif report.report_mode == CalculationMode.REPLACE:
                # An import row that replaces a security (R6.4, wave 3 lane W-I): the record holds
                # the PROPOSED row (names, groups, amount, dates), the security is overwritten with
                # it
                # now, as the desktop's import overwrite does, and its status is worked out from
                # the new dates. A security already gone is in `deleted`: the owner was warned (or
                # forced) and it is NOT created again, so a deleted id never comes back (Q51). An
                # archived security was refused above, `force` or not.
                today = self._clock.today()
                for rec in report.records:
                    if rec.reference_id in deleted:
                        continue
                    security = securities_by_ref_id[rec.reference_id]
                    security.borrower_name = rec.borrower_name
                    security.borrower_group = rec.borrower_group or ""
                    security.depositor_name = rec.depositor_name
                    security.depositor_group = rec.depositor_group
                    security.amount = Money(rec.amount)
                    security.giving_date = rec.giving_date
                    security.due_date = rec.due_date
                    security.due_period = None
                    security.status = StatusEngine.compute(rec.giving_date, rec.due_date, today)
                    security.updated_at = datetime.now()
                    records.replace(rec.reference_id, security)
            else:
                # Normal reports: bulk update dates, then recompute status
                # against the post-extension dates so an approval doesn't
                # leave a security showing its pre-approval status (stale) until
                # the next app-launch RecomputeAllStatuses sweep.
                today = self._clock.today()
                date_updates = []
                status_updates = []
                for rec in report.records:
                    if rec.reference_id in deleted:
                        continue
                    if writes_security_dates(rec):
                        date_updates.append({
                            "reference_id": rec.reference_id,
                            "giving_date": rec.post_extension_giving_date,
                            "due_date": rec.post_extension_due_date,
                        })
                        new_status = StatusEngine.compute(
                            rec.post_extension_giving_date,
                            rec.post_extension_due_date,
                            today,
                        )
                        security = securities_by_ref_id.get(rec.reference_id)
                        # A security paid off (and archived) after this report was
                        # generated is inactive: its dates and status stay as
                        # set by MarkPaidOff/history archival, never as a
                        # normal-report status recompute (KCH-233 review).
                        if (
                            security is not None
                            and security.is_active
                            and new_status != security.status
                        ):
                            status_updates.append((rec.reference_id, new_status))
                if date_updates:
                    records.bulk_update_dates(date_updates)
                if status_updates:
                    records.bulk_update_status(status_updates)

            try:
                uow.reports.mark_approved(report_id, self._clock.now())  # its 6-month clock (Q121)
            except ReportGoneError:
                # The expiry purge deleted the report after it was read above. Nothing is
                # applied: leaving the `with` rolls every security write back. So no approval is
                # in progress either, and the marker goes, or the next start would warn about
                # an approval that never happened (lane DEL fix cycle, N1).
                self._recovery_service.clear()
                raise
            uow.commit()

            self._recovery_service.clear()

        # Published only after the commit above has actually succeeded --
        # each new security's SecurityCreated first, then ReportApproved, matching
        # the order every other mode already publishes in (its own mutation
        # event, then ReportApproved).
        for ref_id in created_security_ref_ids:
            self._event_bus.publish(SecurityCreated(reference_id=ref_id))
        self._event_bus.publish(ReportApproved(report_id=report_id))

        return ApprovalResultDTO(
            success=True,
            duplicate_ref_ids=sorted(duplicates),
            deleted_ref_ids=sorted(deleted),
            requires_confirmation=False,
        )
