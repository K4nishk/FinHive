from __future__ import annotations

from collections.abc import Callable

from finhive_app.application.dtos.report_dto import UndoResultDTO
from finhive_app.application.event_bus import EventBus
from finhive_app.application.interfaces.clock import Clock, SystemClock
from finhive_app.application.use_cases.reports.approve_report import (
    record_to_security_create_dto,
    writes_security_dates,
)
from finhive_app.application.use_cases.reports.get_reports import SAME_DAY
from finhive_app.domain.entities.report import Report, ReportRecord
from finhive_app.domain.events.report_events import ReportReverted
from finhive_app.domain.services.status_engine import StatusEngine
from finhive_app.domain.value_objects.status import CalculationMode, ReportList, ReportStatus

# CalculationMode members ApproveReport treats as "extend the security's dates"
# (bulk_update_dates against post_extension_*, then a status recompute) --
# MONTHLY/DAILY/BOTH share one approval branch (approve_report.py's `else`),
# so they share one undo branch here too. CREATE and PAIDOFF each have their
# own explicit branch below; anything outside these five is refused rather
# than silently falling into this bucket (ORCHESTRATOR RULING).
_EXTEND_MODES = (CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH)

# UPDATE (an agent field edit), DELETE (a bulk delete) and REPLACE (an import row that replaced a
# security, W-I) are refused for every report, by design: no before-values are stored for an edit or
# a replacement, and a deleted security row is not put back (`report_records` holds names, amount
# and dates, but not the status, `created_at` or id).
_NEVER_UNDONE_MODES = (CalculationMode.UPDATE, CalculationMode.DELETE, CalculationMode.REPLACE)


def _written_before_the_same_day_rule(uow, rec: ReportRecord) -> bool:
    if not (rec.post_extension_giving_date and rec.post_extension_due_date):
        return False
    if rec.extension_period != SAME_DAY:
        return False
    moved_to = (rec.post_extension_giving_date, rec.post_extension_due_date)
    if moved_to == (rec.giving_date, rec.due_date):
        return False
    security = uow.securities.get_by_reference_id(rec.reference_id)
    return security is not None and (security.giving_date, security.due_date) == moved_to


class UndoApprovedReport:
    """KCH-244: reverts an APPROVED report, restoring the security state
    ApproveReport overwrote, using the report_records snapshot ApproveReport
    itself read at approval time (report_records.giving_date/due_date is
    never touched by approval -- see plan premise).

    Decisions (KCH-244 plan, orchestrator-accepted):
      - Only an APPROVED report is undoable; PENDING/DECLINED/already-
        REVERTED are refused identically (reason "not_approved") -- calling
        undo twice is a safe no-op on the second call, not an error.
      - A PAIDOFF report is refused outright (reason "paidoff_not_undoable")
        -- MarkPaidOff's archive-to-security_history is one-way, by plan.
      - Conflict detection is check-all-first: every record the original
        approval actually wrote is checked BEFORE anything is undone, and if
        ANY of them conflicts, the WHOLE batch is refused, atomically,
        nothing written (reason "changed_since_approval",
        `conflict_ref_ids` lists every conflicting reference_id). This
        mirrors ApproveReport's own duplicate/deleted pre-check.
      - EXTEND compares identity + the exact dates approval wrote -- never
        status/updated_at (both legitimately change with time/
        RecomputeAllStatuses) and never amount/names (EXTEND's undo never
        writes those). CREATE compares EVERY field approval wrote -- undo
        there removes the whole security from the book (`set_inactive`), so an
        edit to any field, not just dates, must block the undo (review
        cycle 1, MAJOR-1).
      - CREATE undo deactivates the minted security (`set_inactive`) rather than
        deleting it -- keeps the audit trail, and its reference_id stays
        "taken" for CreateSecurity.stage's skip-ahead.
      - EXTEND (MONTHLY/DAILY/BOTH) undo restores the record's own
        giving_date/due_date (the security's PRIOR dates, never touched by
        approval) via bulk_update_dates, then recomputes status against
        those restored dates and `clock.today()`, same UoW/commit as
        mark_reverted.
      - An unknown report_id raises ValueError, matching Approve/DeclineReport.
      - ReportReverted is published only after a successful commit -- never
        on any refusal path.
    """

    def __init__(
        self,
        uow_factory: Callable,
        event_bus: EventBus,
        clock: Clock | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._event_bus = event_bus
        self._clock = clock or SystemClock()

    def execute(self, report_id: str) -> UndoResultDTO:
        with self._uow_factory() as uow:
            report = uow.reports.get_by_report_id(report_id)
            if report is None:
                raise ValueError(f"Report not found: {report_id}")

            if report.status != ReportStatus.APPROVED:
                return UndoResultDTO(success=False, reason="not_approved")

            of_deposits = report.list_name is ReportList.DEPOSITS
            # A paid-off security stays archived; a paid-off deposit can be brought back (Q223).
            if report.report_mode == CalculationMode.PAIDOFF and not of_deposits:
                return UndoResultDTO(success=False, reason="paidoff_not_undoable")

            if report.report_mode in _NEVER_UNDONE_MODES:
                return UndoResultDTO(success=False, reason="unrecognized_report_mode")

            if report.report_mode == CalculationMode.CREATE:
                conflicts = self._create_conflicts(uow, report)
            elif report.report_mode == CalculationMode.PAIDOFF:
                conflicts = self._paidoff_conflicts(uow, report)
            elif report.report_mode in _EXTEND_MODES:
                conflicts = self._extend_conflicts(uow, report)
            else:
                # A future CalculationMode neither branch above knows how to
                # restore -- refuse loudly rather than guess (ORCHESTRATOR
                # RULING), never fall through to the EXTEND bucket.
                return UndoResultDTO(success=False, reason="unrecognized_report_mode")

            if conflicts:
                return UndoResultDTO(
                    success=False,
                    reason="changed_since_approval",
                    conflict_ref_ids=sorted(conflicts),
                )

            if report.report_mode == CalculationMode.CREATE:
                self._undo_create(uow, report)
            elif report.report_mode == CalculationMode.PAIDOFF:
                self._undo_paidoff(uow, report)
            else:
                self._undo_extend(uow, report)

            uow.reports.mark_reverted(report_id, self._clock.now())  # its 6-month clock (Q121)
            uow.commit()

        self._event_bus.publish(ReportReverted(report_id=report_id))
        return UndoResultDTO(success=True)

    # -- conflict detection -------------------------------------------------

    def _create_conflicts(self, uow, report: Report) -> set[str]:
        conflicts: set[str] = set()
        pending_refs = uow.reports.get_pending_reference_ids()
        for rec in report.records:
            ref = rec.reference_id
            security = self._rows(uow, report).get_by_reference_id(ref)
            if security is None or not security.is_active:
                conflicts.add(ref)
                continue
            # Rebuild the SAME DTO approval minted the security from -- including
            # `derive_due_date` -- so a due_period-only record (post_extension
            # _due_date=None, security.due_date derived) is not a false conflict
            # (KCH-244 plan wrinkle).
            #
            # Review cycle 1, MAJOR-1: for CREATE, undo removes the security from
            # the active book entirely (`set_inactive`), so "never compared
            # on amount/names" (true for EXTEND, which only ever touches
            # dates) does NOT hold here -- every field is lost. Compare every
            # field approval wrote, not just the dates, against the same
            # decrypted `dto` `stage()` built the security from.
            dto = record_to_security_create_dto(rec)
            if (
                security.giving_date != dto.giving_date
                or security.due_date != dto.due_date
                or security.borrower_name != dto.borrower_name
                or security.borrower_group != dto.borrower_group
                or security.depositor_name != dto.depositor_name
                or security.depositor_group != dto.depositor_group
                or int(security.amount) != dto.amount
                or security.due_period != dto.due_period
            ):
                conflicts.add(ref)
                continue
            if ref in pending_refs:
                conflicts.add(ref)
        return conflicts

    @staticmethod
    def _paidoff_conflicts(uow, report: Report) -> set[str]:
        """Deposits only: the deposit must still be there, archived."""
        conflicts: set[str] = set()
        for rec in report.records:
            deposit = uow.deposits.get_by_reference_id(rec.reference_id)
            if deposit is None or deposit.is_active:
                conflicts.add(rec.reference_id)
        return conflicts

    def _undo_paidoff(self, uow, report: Report) -> None:
        today = self._clock.today()
        for rec in report.records:
            deposit = uow.deposits.get_by_reference_id(rec.reference_id)
            status = StatusEngine.compute(deposit.giving_date, deposit.due_date, today)
            uow.deposits.set_active(rec.reference_id, status)

    def _extend_conflicts(self, uow, report: Report) -> set[str]:
        conflicts: set[str] = set()
        pending_refs = uow.reports.get_pending_reference_ids()
        for rec in self._applied_extend_records(uow, report):
            ref = rec.reference_id
            security = self._rows(uow, report).get_by_reference_id(ref)
            if security is None or not security.is_active:
                conflicts.add(ref)
                continue
            if (
                security.giving_date != rec.post_extension_giving_date
                or security.due_date != rec.post_extension_due_date
            ):
                conflicts.add(ref)
                continue
            if ref in pending_refs:
                conflicts.add(ref)
        return conflicts

    @staticmethod
    def _rows(uow, report: Report):
        return uow.deposits if report.list_name is ReportList.DEPOSITS else uow.securities

    @staticmethod
    def _applied_extend_records(uow, report: Report) -> list[ReportRecord]:
        """Only the records approval actually wrote -- same skip predicate
        ApproveReport's own EXTEND branch uses (`writes_security_dates`: it has new
        dates and is not a same-day row). A record either side of that
        predicate never had its security dates touched by approval, so undo must
        leave it alone too.

        One more kind of row: a same-day row (period 0) that an approval BEFORE the same-day
        rule wrote anyway (the desktop could type 0, and its new dates were the security's old due
        date). Its security sits at exactly those new dates, which differ from the row's own dates;
        undo restores it, as it always did. A same-day row approved under the rule leaves the
        security at its own dates, so it never matches and stays skipped (S2)."""
        applied = []
        of_deposits = report.list_name is ReportList.DEPOSITS
        for rec in report.records:
            # A plain deposits interest report has no new dates, so none of its rows count (Q211).
            if writes_security_dates(rec) or (
                not of_deposits and _written_before_the_same_day_rule(uow, rec)
            ):
                applied.append(rec)
        return applied

    # -- restoration ----------------------------------------------------

    def _undo_create(self, uow, report: Report) -> None:
        for rec in report.records:
            self._rows(uow, report).set_inactive(rec.reference_id)

    def _undo_extend(self, uow, report: Report) -> None:
        today = self._clock.today()
        date_updates = []
        status_updates = []
        for rec in self._applied_extend_records(uow, report):
            date_updates.append(
                {
                    "reference_id": rec.reference_id,
                    "giving_date": rec.giving_date,
                    "due_date": rec.due_date,
                }
            )
            security = self._rows(uow, report).get_by_reference_id(rec.reference_id)
            new_status = StatusEngine.compute(rec.giving_date, rec.due_date, today)
            if new_status != security.status:
                status_updates.append((rec.reference_id, new_status))
        if date_updates:
            self._rows(uow, report).bulk_update_dates(date_updates)
        if status_updates:
            self._rows(uow, report).bulk_update_status(status_updates)
