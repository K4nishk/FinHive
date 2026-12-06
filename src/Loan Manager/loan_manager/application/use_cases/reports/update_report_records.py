"""Modify a pending report: save a batch of row changes in one transaction (wave 4, lane W-M).

Decisions Q63 to Q71, Q77 to Q79. The rows a Modify may change are Period, Unit and TDS; the
rates never change here (Q78). Each changed row is worked out again with `recalculate_record`
(interest, commission from the commission rate whatever TDS says, TDS amount, cheque, new
dates; a same-day row keeps the loan's amount and every new figure is 0.00).

All or nothing. The unit of work takes the ledger's write lock first, then the report is read
and claimed with a compare-and-swap on the version the caller read, so a save that races an
approval or a rejection has one winner: the loser gets `StaleVersionError` and nothing of its
batch is written (the W-A fix for W-C's record edit is the model).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from loan_manager.application.dtos.report_dto import ReportDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.use_cases.reports.get_reports import (
    recalculate_record,
    remember_original,
    report_to_dto,
)
from loan_manager.application.use_cases.reports.report_errors import (
    RecordNotFoundError,
    ReportNotFoundError,
    ReportNotModifiableError,
    ReportNotPendingError,
)
from loan_manager.application.write_lock import lock_for_write
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportStatus,
)

# Q65: Monthly, Daily, Both and Paid-off. Not Create, Update, Delete or Replace.
MODIFIABLE_MODES = frozenset(
    {CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH, CalculationMode.PAIDOFF}
)
# Q71: a Monthly or Daily report whose rows mix months and days becomes Both. A Paid-off report
# keeps its mode: approval archives its loans, whatever the unit of a row says.
_RELABELLED = frozenset({CalculationMode.MONTHLY, CalculationMode.DAILY})


@dataclass(frozen=True)
class RecordChange:
    """What one row should say after the save."""

    record_id: int
    extension_period: int
    extension_period_unit: ExtensionPeriodUnit
    tds_flag: bool


class UpdateReportRecords:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(
        self,
        report_id: str,
        changes: Sequence[RecordChange],
        expected_version: int,
        modified_by: str,
    ) -> ReportDTO:
        """Save `changes` to the Pending report `report_id`, which the caller read at
        `expected_version`; return the report as it stands. A row that already says what the
        change says is left alone (no new version, no original kept). When no row differs,
        nothing is written at all.

        Raises `ReportNotFoundError`, `StaleVersionError`, `ReportNotPendingError`,
        `ReportNotModifiableError` or `RecordNotFoundError` (a row that is not in this report),
        each before anything is written."""
        from loan_manager.infrastructure.database.models import ReportModel, ReportRecordModel
        from loan_manager.infrastructure.database.versioning import compare_and_swap

        with self._uow_factory() as uow:
            lock_for_write(uow)
            session = uow.session
            parent = (
                session.query(ReportModel).filter(ReportModel.report_id == report_id).first()
            )
            if parent is None:
                raise ReportNotFoundError
            if parent.row_version != expected_version:
                raise StaleVersionError(parent.row_version)
            if parent.status != ReportStatus.PENDING.value:
                raise ReportNotPendingError
            mode = CalculationMode(parent.report_mode)
            if mode not in MODIFIABLE_MODES:
                raise ReportNotModifiableError

            rows = {
                row.id: row
                for row in session.query(ReportRecordModel).filter(
                    ReportRecordModel.report_id == report_id
                )
            }
            wanted = {change.record_id: change for change in changes}
            if len(wanted) != len(changes) or not set(wanted) <= set(rows):
                raise RecordNotFoundError
            changed = [
                change
                for change in wanted.values()
                if (
                    rows[change.record_id].extension_period,
                    rows[change.record_id].extension_period_unit,
                    rows[change.record_id].tds_flag,
                )
                != (change.extension_period, change.extension_period_unit.value, change.tds_flag)
            ]

            if changed:
                after = {row_id: row.extension_period_unit for row_id, row in rows.items()}
                after.update({c.record_id: c.extension_period_unit.value for c in changed})
                units = set(after.values())
                now = datetime.now()

                def claim() -> None:
                    parent.updated_at = now
                    parent.modified_by = modified_by
                    parent.modified_at = now
                    if len(units) > 1 and mode in _RELABELLED:
                        parent.report_mode = CalculationMode.BOTH.value
                    # D-19 item 21: an AGENT proposal the owner edited (tracked reports only).
                    if parent.actor == "AGENT" and parent.owner_edited is not None:
                        parent.owner_edited = True

                # The claim first: a writer that got in after the read above makes this fail,
                # before any row of the batch is written.
                compare_and_swap(session, parent, expected_version, claim)

                for change in changed:
                    row = rows[change.record_id]
                    before = (row.extension_period, row.extension_period_unit, row.tds_flag)
                    row.extension_period = change.extension_period
                    row.extension_period_unit = change.extension_period_unit.value
                    row.tds_flag = change.tds_flag
                    recalculate_record(row)
                    remember_original(row, before)
                session.flush()
                uow.commit()

            report = uow.reports.get_by_report_id(report_id)
            assert report is not None  # the write lock is released only at the end of the block
            return report_to_dto(report)
