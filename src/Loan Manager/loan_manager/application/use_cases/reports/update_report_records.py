"""Modify a pending report: save a batch of row changes in one transaction (wave 4, lane W-M).

Decisions Q63 to Q71, Q77 to Q79, Q113. The rows a Modify may change are Period, Unit, TDS and
the row's Interest %. A report has one total rate (interest + commission) that never changes
here: a new Interest % moves the commission to the row's total less it (Q113, which reverses
Q78's lock on both rates). Each changed row is worked out again with `recalculate_record`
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
from decimal import Decimal

from loan_manager.application.dtos.report_dto import ReportDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.interfaces.clock import Clock
from loan_manager.application.use_cases.reports.get_reports import (
    SAME_DAY,
    label_for_units,
    modified_stamp,
    recalculate_record,
    remember_original,
    report_to_dto,
)
from loan_manager.application.use_cases.reports.report_errors import (
    PeriodOutOfRange,
    RateOutOfRange,
    RateSplitMismatch,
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

# Q65 as amended by Q102: Monthly, Daily and Both. Not Create, Update, Delete, Replace or
# Paid-off (a Paid-off row's period is a result of its paid-off date, not an input).
MODIFIABLE_MODES = frozenset({CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH})
# A period is 0 to 999 when a row is CHANGED to it. A row sent back as it already is may keep a
# period outside that (a one-loan extend allows up to 3650 days, N3).
MIN_PERIOD, MAX_PERIOD = SAME_DAY, 999
# A row's rates are worked out at four places, exactly (`Decimal`, never a float). The ledger
# stores two, and both of a row's rates have at most two, so nothing is ever rounded away.
RATE_PLACES = Decimal("0.0001")


@dataclass(frozen=True)
class RecordChange:
    """What one row should say after the save."""

    record_id: int
    extension_period: int
    extension_period_unit: ExtensionPeriodUnit
    tds_flag: bool
    # Q113: the row's new Interest %, or None to leave its split alone. `commission_rate`, when
    # given, must equal the row's total less `interest_rate`.
    interest_rate: Decimal | None = None
    commission_rate: Decimal | None = None


def commission_after(row, change: RecordChange, index: int) -> Decimal | None:
    """The commission rate a row has after `change`: its current total (interest + commission)
    less the new interest rate. None when the change names no interest rate. Raises
    `RateOutOfRange` for an interest rate below 0 or above the total, and `RateSplitMismatch`
    for a commission rate that is not the total less the interest."""
    if change.interest_rate is None:
        return None
    total = Decimal(row.interest_rate) + Decimal(row.commission_rate)
    interest = change.interest_rate
    if not Decimal(0) <= interest <= total:
        raise RateOutOfRange(index)
    commission = (total - interest).quantize(RATE_PLACES)
    if change.commission_rate is not None and change.commission_rate != commission:
        raise RateSplitMismatch(index)
    return commission


class UpdateReportRecords:
    def __init__(self, uow_factory: Callable, clock: Clock | None = None) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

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
        `ReportNotModifiableError`, `RecordNotFoundError` (a row that is not in this report) or
        `PeriodOutOfRange` (a row changed to a period outside 0 to 999), `RateOutOfRange` (an
        interest rate outside 0 to the row's total) or `RateSplitMismatch`, each before anything
        is written. After a change, the report takes the label of the units its rows hold (Q103)."""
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
            new_commission: dict[int, Decimal | None] = {}
            for index, change in enumerate(changes):
                kept = rows[change.record_id].extension_period == change.extension_period
                if not kept and not MIN_PERIOD <= change.extension_period <= MAX_PERIOD:
                    raise PeriodOutOfRange(index)
                new_commission[change.record_id] = commission_after(
                    rows[change.record_id], change, index
                )
            changed = [
                change
                for change in wanted.values()
                if (
                    rows[change.record_id].extension_period,
                    rows[change.record_id].extension_period_unit,
                    rows[change.record_id].tds_flag,
                    rows[change.record_id].interest_rate,
                )
                != (
                    change.extension_period,
                    change.extension_period_unit.value,
                    change.tds_flag,
                    rows[change.record_id].interest_rate
                    if change.interest_rate is None
                    else change.interest_rate,
                )
            ]

            if changed:
                after = {row_id: row.extension_period_unit for row_id, row in rows.items()}
                after.update({c.record_id: c.extension_period_unit.value for c in changed})
                now = datetime.now()
                stamp = modified_stamp(self._clock)
                label = label_for_units(mode, after.values())

                def claim() -> None:
                    parent.updated_at = now
                    parent.modified_by = modified_by
                    parent.modified_at = stamp
                    parent.report_mode = label.value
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
                    if change.interest_rate is not None:
                        row.interest_rate = change.interest_rate
                        row.commission_rate = new_commission[change.record_id]
                    recalculate_record(row)
                    remember_original(row, before)
                session.flush()
                uow.commit()

            report = uow.reports.get_by_report_id(report_id)
            assert report is not None  # the write lock is released only at the end of the block
            return report_to_dto(report)
