from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from finhive_app.application.dtos.report_dto import (
    ReportDTO,
    ReportRecordDTO,
    ReportRecordUpdateDTO,
)
from finhive_app.application.interfaces.clock import Clock
from finhive_app.application.security_dates import add_to_date
from finhive_app.application.use_cases.reports.report_errors import (
    RateOutOfRange,
    RecordNotFoundError,
    ReportNotModifiableError,
    ReportNotPendingError,
)
from finhive_app.domain.services.report_figures import balance, work_out
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportList,
    ReportStatus,
)

# Period 0 is "Same day" (Q67): the payment arrived the day the report was made.
SAME_DAY = 0
# A row's rates are worked out at four places, exactly (`Decimal`, never a float). The ledger
# stores two, and both of a row's rates have at most two, so nothing is ever rounded away.
RATE_PLACES = Decimal("0.0001")

# Q103 (clarifies Q71): after a change through the API, a report of one of these labels takes the
# label of the units its rows hold. Delete and Paid-off (and the other kinds) keep theirs.
RELABELLED_MODES = frozenset({CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH})


def label_for_units(mode: CalculationMode, units) -> CalculationMode:
    """The label a report takes after its rows change: all months = Monthly, all days = Daily,
    mixed = Both (Q103). `units` are the units of EVERY row after the change, as strings or
    `ExtensionPeriodUnit`s. A report of another kind keeps its label."""
    if mode not in RELABELLED_MODES:
        return mode
    held = {ExtensionPeriodUnit(u) for u in units}
    if held == {ExtensionPeriodUnit.MONTHS}:
        return CalculationMode.MONTHLY
    if held == {ExtensionPeriodUnit.DAYS}:
        return CalculationMode.DAILY
    return CalculationMode.BOTH if held else mode


def modified_stamp(clock: Clock | None = None) -> datetime:
    """When a report was modified: the container clock's day with the wall-clock time (the clock
    has no `now`). With no clock, the wall clock."""
    now = datetime.now()
    if clock is None:
        return now
    return datetime.combine(clock.today(), now.time())


def report_to_dto(r, conflict_ref_ids: tuple[str, ...] = ()) -> ReportDTO:
    """Map a domain `Report` to its DTO. Module-level (KCH-245) so both
    `GetPendingReports` and `GetRecentlyApprovedReports` build the identical
    DTO shape from one place instead of drifting field-by-field.
    `conflict_ref_ids` is caller-computed -- this function itself never
    looks at other reports."""
    return ReportDTO(
        id=r.id,
        report_id=str(r.report_id),
        report_mode=r.report_mode,
        status=r.status,
        records=[
            ReportRecordDTO(
                id=rec.id,
                report_id=rec.report_id,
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
                row_version=rec.row_version,
                original_period=rec.original_period,
                original_unit=rec.original_unit,
                original_tds=rec.original_tds,
                original_interest_rate=rec.original_interest_rate,
                original_commission_rate=rec.original_commission_rate,
                balance_amount=balance(
                    r.list_name, rec.interest_amount, rec.commission_amount
                ),
            )
            for rec in r.records
        ],
        created_at=r.created_at,
        updated_at=r.updated_at,
        actor=r.actor,
        user_request=r.user_request,
        turn_id=r.turn_id,
        conflict_ref_ids=sorted(conflict_ref_ids),
        row_version=r.row_version,
        modified_by=r.modified_by,
        modified_at=r.modified_at,
        decided_by=r.decided_by,
        decided_at=r.decided_at,
        expires_at=r.expires_at,
        list_name=r.list_name,
    )


def recalculate_record(
    record_model,
    same_day_keeps_dates: bool = True,
    list_name: ReportList = ReportList.SECURITIES,
) -> None:
    """Work a report record's amounts and new dates out again from its own amount, rates,
    period, unit and TDS flag (the one place the desktop's cell edit and the API's two edit
    routes share).

    Commission follows the commission rate whatever TDS says (Q77). A SAME-DAY row (period 0,
    Q67, Q68, Q79) is a record only: it keeps the security's amount, its interest, commission, TDS
    and cheque are 0.00, and its new dates equal its old dates (so approval, which skips a
    same-day row, leaves the security alone).

    `same_day_keeps_dates=False` is the desktop's cell edit (it does not pass the API's
    `require_pending`): a typed 0 there still works its dates out as before (new giving date =
    the old due date), so nothing the desktop shows changes in this lane. The desktop lane (W-D)
    decides what its 0 looks like."""
    unit = ExtensionPeriodUnit(record_model.extension_period_unit)
    period = record_model.extension_period
    figures = work_out(
        list_name,
        record_model.amount,
        record_model.interest_rate,
        record_model.commission_rate,
        period,
        unit,
        record_model.tds_flag,
    )
    record_model.interest_amount = figures.interest
    record_model.commission_amount = figures.commission
    record_model.tds_amount = figures.tds
    record_model.chq_amount = figures.chq
    if list_name is ReportList.DEPOSITS and record_model.post_extension_due_date is None:
        return  # a deposits interest report moves no date (Q211); an extend report has one

    # Recalculate post-extension dates when period or unit changes
    if record_model.due_date is not None:
        if period == SAME_DAY and same_day_keeps_dates:
            record_model.post_extension_giving_date = record_model.giving_date
            record_model.post_extension_due_date = record_model.due_date
            return
        # `add_to_date` turns a sum that leaves the calendar into `DateOutOfRange` (a 422 in the
        # API) instead of an OverflowError (N4). Worked out first: nothing is half written.
        new_due = add_to_date(record_model.due_date, period, unit)
        record_model.post_extension_giving_date = record_model.due_date
        record_model.post_extension_due_date = new_due


def remember_original(record_model, before: tuple) -> None:
    """Keep what the row said before its FIRST change of period, unit or TDS (Q70). `before` is
    `(period, unit, tds_flag)` as read before the edit. Set once, never again: a row that was
    changed already keeps its first values."""
    if record_model.original_period is not None:
        return
    after = (
        record_model.extension_period,
        record_model.extension_period_unit,
        record_model.tds_flag,
    )
    if after != before:
        record_model.original_period, record_model.original_unit, record_model.original_tds = before


def record_model_to_dto(
    record_model, list_name: ReportList = ReportList.SECURITIES
) -> ReportRecordDTO:
    return ReportRecordDTO(
        id=record_model.id,
        report_id=record_model.report_id,
        reference_id=record_model.reference_id,
        borrower_name=record_model.borrower_name,
        depositor_name=record_model.depositor_name,
        depositor_group=record_model.depositor_group,
        amount=record_model.amount,
        giving_date=record_model.giving_date,
        due_date=record_model.due_date,
        extension_period=record_model.extension_period,
        extension_period_unit=ExtensionPeriodUnit(record_model.extension_period_unit),
        interest_rate=record_model.interest_rate,
        commission_rate=record_model.commission_rate,
        tds_flag=record_model.tds_flag,
        interest_amount=record_model.interest_amount,
        commission_amount=record_model.commission_amount,
        tds_amount=record_model.tds_amount,
        chq_amount=record_model.chq_amount,
        post_extension_giving_date=record_model.post_extension_giving_date,
        post_extension_due_date=record_model.post_extension_due_date,
        paidoff_date=record_model.paidoff_date,
        borrower_group=record_model.borrower_group,
        due_period=record_model.due_period,
        row_version=record_model.row_version,
        original_period=record_model.original_period,
        original_unit=(
            ExtensionPeriodUnit(record_model.original_unit)
            if record_model.original_unit is not None
            else None
        ),
        original_tds=record_model.original_tds,
        original_interest_rate=record_model.original_interest_rate,
        original_commission_rate=record_model.original_commission_rate,
        balance_amount=balance(
            list_name, record_model.interest_amount, record_model.commission_amount
        ),
    )


class GetPendingReports:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(self) -> list[ReportDTO]:
        with self._uow_factory() as uow:
            reports = uow.reports.get_all_pending()

        # KCH-245: a reference_id shared by TWO OR MORE pending reports is a
        # conflict -- approving one first would silently make the other
        # stale. CREATE-mode records carry reference_id=None until approval
        # (see Report.__post_init__) and must never count as "shared" with
        # each other, so they are filtered out here exactly like
        # ApproveReport's own `report_ref_ids` does.
        ref_id_to_reports: dict[str, set[str]] = {}
        for r in reports:
            report_id = str(r.report_id)
            for rec in r.records:
                if rec.reference_id is not None:
                    ref_id_to_reports.setdefault(rec.reference_id, set()).add(report_id)
        conflicted_refs = {
            ref_id for ref_id, report_ids in ref_id_to_reports.items() if len(report_ids) >= 2
        }

        result = []
        for r in reports:
            own_refs = {rec.reference_id for rec in r.records if rec.reference_id is not None}
            result.append(report_to_dto(r, tuple(own_refs & conflicted_refs)))
        return result


def split_commission(row, interest: Decimal, index: int = 0) -> Decimal:
    """The commission rate a row has when its interest rate becomes `interest` (Q113): the row's
    current total (interest + commission) less `interest`, exact, at four places. Raises
    `RateOutOfRange(index)` for an interest rate below 0 or above that total."""
    total = Decimal(row.interest_rate) + Decimal(row.commission_rate)
    if not Decimal(0) <= interest <= total:
        raise RateOutOfRange(index)
    return (total - interest).quantize(RATE_PLACES)


def check_deposit_rate(rate: Decimal, index: int = 0) -> None:
    """A deposit's two rates are set each on its own: Q113's one total is a securities rule."""
    if not Decimal(0) <= rate <= Decimal(100):
        raise RateOutOfRange(index)


def _changes_row(record_model, dto: ReportRecordUpdateDTO) -> bool:
    """True when `dto` names a value that differs from what the row holds now."""
    named = {
        "extension_period": dto.extension_period,
        "extension_period_unit": (
            dto.extension_period_unit.value if dto.extension_period_unit is not None else None
        ),
        "interest_rate": dto.interest_rate,
        "commission_rate": dto.commission_rate,
        "tds_flag": dto.tds_flag,
    }
    return any(
        value is not None and getattr(record_model, field) != value
        for field, value in named.items()
    )


class UpdateReportRecord:
    def __init__(self, uow_factory: Callable) -> None:
        self._uow_factory = uow_factory

    def execute(
        self,
        report_id: str,
        record_id: int,
        dto: ReportRecordUpdateDTO,
        expected_version: int | None = None,
        require_pending: bool = False,
        modified_by: str | None = None,
        clock: Clock | None = None,
    ) -> ReportRecordDTO:
        """Edit one record of a PENDING report; the amounts and post-extension dates are
        recomputed and the report's `updated_at` moves.

        `expected_version` (Q43): the record's `row_version` the caller read. A stale one raises
        `StaleVersionError`; the write is then refused whole. The parent report's own
        `row_version` goes up in the same transaction (through `checked_update`), so an approval
        that read the report before this edit is stale too. With no version named (the desktop)
        the write is unguarded, as it always was.

        `require_pending` (the API): refuse a report that is no longer Pending with
        `ReportNotPendingError`. It also claims the parent report against the version read with
        that check (`compare_and_swap`, in this transaction, before the record is written), so
        an approval or a rejection that commits after the check makes the edit fail with
        `StaleVersionError` and change nothing, instead of landing on a decided report. The
        desktop never edits a decided report, so it leaves this off and keeps the plain bump.

        With `require_pending` the edit is a Modify of the report, as `UpdateReportRecords` is
        (S4, Q102, Q103): a Paid-off report is refused (`ReportNotModifiableError`), and the claim
        also sets `modified_by` and `modified_at` (when the row really changes) and gives a
        Monthly, Daily or Both report the label of the units its rows hold. The desktop branch
        (no `require_pending`) does none of that."""
        from finhive_app.infrastructure.database.blind_index_sync import checked_update
        from finhive_app.infrastructure.database.models import ReportModel, ReportRecordModel
        from finhive_app.infrastructure.database.versioning import compare_and_swap

        with self._uow_factory() as uow:
            record_model = uow.reports.get_record_by_id(record_id)
            if record_model is None or record_model.report_id != report_id:
                raise RecordNotFoundError
            list_name = ReportList(record_model.report.list_name)
            parent = None
            parent_version = 0
            if require_pending:
                parent = (
                    uow.session.query(ReportModel)
                    .filter(ReportModel.report_id == report_id)
                    .first()
                )
                if parent is None or parent.status != ReportStatus.PENDING.value:
                    raise ReportNotPendingError
                if parent.report_mode == CalculationMode.PAIDOFF.value:
                    raise ReportNotModifiableError
                parent_version = parent.row_version

            # The API's one-total rule (Q113): the interest rate moves the split and the
            # commission follows. Worked out before anything is written. The desktop branch
            # (no `require_pending`) keeps setting each rate on its own. A stale version is
            # answered first (the compare-and-swap below), as a conflict beats a bad value.
            version_is_current = (
                expected_version is None or record_model.row_version == expected_version
            )
            if require_pending and dto.interest_rate is not None and version_is_current:
                if list_name is ReportList.DEPOSITS:
                    check_deposit_rate(dto.interest_rate)  # the commission stays as it is
                else:
                    split = split_commission(record_model, dto.interest_rate)
                    dto = dto.model_copy(update={"commission_rate": split})

            before = (
                record_model.extension_period,
                record_model.extension_period_unit,
                record_model.interest_rate,
                record_model.commission_rate,
                record_model.tds_flag,
            )

            def apply() -> None:
                if dto.extension_period is not None:
                    record_model.extension_period = dto.extension_period
                if dto.extension_period_unit is not None:
                    record_model.extension_period_unit = dto.extension_period_unit.value
                if dto.interest_rate is not None:
                    record_model.interest_rate = dto.interest_rate
                if dto.commission_rate is not None:
                    record_model.commission_rate = dto.commission_rate
                if dto.tds_flag is not None:
                    record_model.tds_flag = dto.tds_flag
                recalculate_record(
                    record_model, same_day_keeps_dates=require_pending, list_name=list_name
                )
                remember_original(record_model, (before[0], before[1], before[4]))

            if parent is not None:
                # The claim (W-A review of afdda98): the parent has to be the report this edit
                # saw as Pending. It also raises the parent's version, as the bump below does.
                changes_row = _changes_row(record_model, dto)
                other_units = [
                    unit
                    for (unit,) in uow.session.query(ReportRecordModel.extension_period_unit)
                    .filter(
                        ReportRecordModel.report_id == report_id,
                        ReportRecordModel.id != record_id,
                    )
                    .all()
                ]
                unit_after = (
                    dto.extension_period_unit.value
                    if dto.extension_period_unit is not None
                    else record_model.extension_period_unit
                )
                stamp = modified_stamp(clock)

                def claim() -> None:
                    parent.updated_at = datetime.now()
                    if changes_row:
                        parent.modified_by = modified_by
                        parent.modified_at = stamp
                        parent.report_mode = label_for_units(
                            CalculationMode(parent.report_mode), [*other_units, unit_after]
                        ).value

                compare_and_swap(uow.session, parent, parent_version, claim)

            if expected_version is None:
                apply()
                uow.session.flush()
            else:
                compare_and_swap(uow.session, record_model, expected_version, apply)

            after = (
                record_model.extension_period,
                record_model.extension_period_unit,
                record_model.interest_rate,
                record_model.commission_rate,
                record_model.tds_flag,
            )

            # Update report.updated_at
            # Through `checked_update` like every bulk update, so the report's own
            # `row_version` goes up with it (Q43). The API's claim above did that already.
            if parent is None:
                checked_update(
                    uow.session.query(ReportModel).filter(ReportModel.report_id == report_id),
                    {"updated_at": datetime.now()},
                    synchronize_session="fetch",
                )

            # D-19 item 21: a value of an AGENT proposal changed, so the owner
            # edited it. A flag only (no values); an edit that changes nothing
            # does not count. Same transaction as the edit itself.
            if after != before:
                checked_update(
                    uow.session.query(ReportModel).filter(
                        ReportModel.report_id == report_id,
                        ReportModel.actor == "AGENT",
                        # tracked reports only (NULL stays unknown), and only
                        # while the owner has not decided yet
                        ReportModel.owner_edited.is_not(None),
                        ReportModel.status == ReportStatus.PENDING.value,
                    ),
                    {"owner_edited": True},
                    synchronize_session="fetch",
                )

            uow.commit()

            return record_model_to_dto(record_model, list_name)
