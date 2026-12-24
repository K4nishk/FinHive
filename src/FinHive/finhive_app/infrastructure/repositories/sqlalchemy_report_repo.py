from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from finhive_app.domain.entities.report import Report, ReportRecord
from finhive_app.domain.repositories.report_repository import (
    DuplicateReportIdError,
    IReportRepository,
    ReportGoneError,
)
from finhive_app.domain.services.report_expiry import expires_at_for
from finhive_app.domain.value_objects.report_id import ReportId
from finhive_app.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportList,
    ReportStatus,
)
from finhive_app.infrastructure.database.blind_index_sync import checked_update
from finhive_app.infrastructure.database.models import (
    AgentDecisionTallyModel,
    ReportModel,
    ReportRecordModel,
)
from finhive_app.infrastructure.database.versioning import compare_and_delete, compare_and_swap


def _to_stored(moment: datetime) -> datetime:
    """A timezone-aware moment as the ledger keeps it: UTC, without the zone (Alembic 0011)."""
    if moment.tzinfo is None:
        raise ValueError("a decision time or an expiry must be timezone-aware")
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _from_stored(stored: datetime | None) -> datetime | None:
    """The ledger's UTC moment, with the zone put back."""
    return stored.replace(tzinfo=timezone.utc) if stored is not None else None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _agent_outcome(model: ReportModel) -> str | None:
    """How a decided AGENT report counts in the agent's approval rate (the same split as
    `SqlAlchemyMetricsStore.proposal_decisions`), or None when it does not count."""
    if model.actor != ReportActor.AGENT.value or model.status not in _DECIDED_WORDS:
        return None
    if model.owner_edited is None:
        return "untracked"
    if model.status == ReportStatus.DECLINED.value:
        return "rejected"
    return "approved_edited" if model.owner_edited else "approved"


_DECIDED_WORDS = frozenset(
    s.value for s in (ReportStatus.APPROVED, ReportStatus.REVERTED, ReportStatus.DECLINED)
)


def report_model_to_entity(model: ReportModel) -> Report:
    """Map ORM model to domain entity."""
    records = [
        ReportRecord(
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
            extension_period_unit=ExtensionPeriodUnit(r.extension_period_unit),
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
            row_version=r.row_version,
            original_period=r.original_period,
            original_unit=(
                ExtensionPeriodUnit(r.original_unit) if r.original_unit is not None else None
            ),
            original_tds=r.original_tds,
            original_interest_rate=r.original_interest_rate,
            original_commission_rate=r.original_commission_rate,
        )
        for r in model.records
    ]

    return Report(
        id=model.id,
        report_id=ReportId(model.report_id),
        report_mode=CalculationMode(model.report_mode),
        status=ReportStatus(model.status),
        records=records,
        created_at=model.created_at,
        updated_at=model.updated_at,
        actor=ReportActor(model.actor),
        user_request=model.user_request,
        turn_id=model.turn_id,
        row_version=model.row_version,
        modified_by=model.modified_by,
        modified_at=model.modified_at,
        decided_by=model.decided_by,
        decided_at=_from_stored(model.decided_at),
        expires_at=_from_stored(model.expires_at),
        list_name=ReportList(model.list_name),
    )


def report_record_to_model(record: ReportRecord) -> ReportRecordModel:
    """Map domain ReportRecord to ORM model."""
    return ReportRecordModel(
        report_id=record.report_id,
        reference_id=record.reference_id,
        borrower_name=record.borrower_name,
        depositor_name=record.depositor_name,
        depositor_group=record.depositor_group,
        amount=record.amount,
        giving_date=record.giving_date,
        due_date=record.due_date,
        extension_period=record.extension_period,
        extension_period_unit=record.extension_period_unit.value,
        interest_rate=record.interest_rate,
        commission_rate=record.commission_rate,
        tds_flag=record.tds_flag,
        interest_amount=record.interest_amount,
        commission_amount=record.commission_amount,
        tds_amount=record.tds_amount,
        chq_amount=record.chq_amount,
        post_extension_giving_date=record.post_extension_giving_date,
        post_extension_due_date=record.post_extension_due_date,
        paidoff_date=record.paidoff_date,
        borrower_group=record.borrower_group,
        due_period=record.due_period,
        # Q131: a row is written with the rate pair it is made with, unless it already names one.
        original_interest_rate=(
            record.original_interest_rate
            if record.original_interest_rate is not None
            else record.interest_rate
        ),
        original_commission_rate=(
            record.original_commission_rate
            if record.original_commission_rate is not None
            else record.commission_rate
        ),
    )


class SqlAlchemyReportRepository(IReportRepository):
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_report_id(self, report_id: str) -> Report | None:
        model = (
            self._session.query(ReportModel)
            .options(joinedload(ReportModel.records))
            .filter(ReportModel.report_id == report_id)
            .first()
        )
        if model is None:
            return None
        return report_model_to_entity(model)

    def get_all_pending(self) -> list[Report]:
        models = (
            self._session.query(ReportModel)
            .options(joinedload(ReportModel.records))
            .filter(ReportModel.status == ReportStatus.PENDING.value)
            .order_by(ReportModel.id)  # the order they were made, not the heap's
            .all()
        )
        # Deduplicate due to joinedload producing duplicates
        seen = set()
        unique = []
        for m in models:
            if m.id not in seen:
                seen.add(m.id)
                unique.append(m)
        return [report_model_to_entity(m) for m in unique]

    def get_recent_approved(self, limit: int) -> list[Report]:
        """KCH-245: the Recently Approved list for the approvals tab's undo
        panel. `selectinload`, not `joinedload` -- `joinedload` on a
        one-to-many alongside `LIMIT` multiplies/truncates rows at the SQL
        level (the classic collection+limit trap); `selectinload` issues a
        second, separate `WHERE report_id IN (...)` query for `records`
        after the limited `reports` query has already run, so `limit`
        applies to REPORTS, not to the join's row count."""
        models = (
            self._session.query(ReportModel)
            .options(selectinload(ReportModel.records))
            .filter(ReportModel.status == ReportStatus.APPROVED.value)
            .order_by(ReportModel.updated_at.desc(), ReportModel.id.desc())
            .limit(limit)
            .all()
        )
        return [report_model_to_entity(m) for m in models]

    def get_page_by_status(
        self, status: ReportStatus | None, limit: int, after: tuple[datetime, int] | None = None
    ) -> list[Report]:
        """One page of reports in `status` (every status when None), newest first. Two queries
        however many rows (reports, then one `IN` query for their records), never one per
        report."""
        query = self._session.query(ReportModel).options(selectinload(ReportModel.records))
        if status is not None:
            query = query.filter(ReportModel.status == status.value)
        if after is not None:
            when, row_id = after
            query = query.filter(
                or_(
                    ReportModel.updated_at < when,
                    and_(ReportModel.updated_at == when, ReportModel.id < row_id),
                )
            )
        models = (
            query.order_by(ReportModel.updated_at.desc(), ReportModel.id.desc())
            .limit(limit)
            .all()
        )
        return [report_model_to_entity(m) for m in models]

    def save(self, report: Report) -> Report:
        """Insert new report with its records."""
        model = ReportModel(
            report_id=str(report.report_id),
            report_mode=report.report_mode.value,
            list_name=report.list_name.value,
            status=report.status.value,
            created_at=report.created_at,
            updated_at=report.updated_at,
            actor=report.actor.value,
            user_request=report.user_request,
            turn_id=report.turn_id,
            # D-19 item 21: an agent proposal starts as "not edited"; a form
            # report is not tracked (NULL).
            owner_edited=False if report.actor is ReportActor.AGENT else None,
            # Q121: a new report's clock starts now. The maker sets it from its own clock; a
            # caller that did not still gets one, so no report is ever kept for good.
            expires_at=_to_stored(
                report.expires_at or expires_at_for(report.status, _utc_now())
            ),
        )
        for record in report.records:
            model.records.append(report_record_to_model(record))

        self._session.add(model)
        try:
            self._session.flush()
        except IntegrityError as exc:
            if not self._is_report_id_clash(exc):
                raise
            raise DuplicateReportIdError(str(report.report_id)) from None
        return report_model_to_entity(model)

    @staticmethod
    def _is_report_id_clash(exc: IntegrityError) -> bool:
        """True only for a UNIQUE violation on `reports.report_id` (the driver's error code
        decides the kind; the text only names the column)."""
        orig = exc.orig
        text = str(orig).lower()
        state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if isinstance(state, str) and not state.startswith("SQLITE"):
            return state == "23505" and "report_id" in text
        name = getattr(orig, "sqlite_errorname", None)
        unique = (
            name == "SQLITE_CONSTRAINT_UNIQUE" if name else text.startswith("unique constraint")
        )
        return unique and "reports.report_id" in text

    def _decide(self, report_id: str, status: ReportStatus, at: datetime | None) -> None:
        """Move the report to `status` and start that status's clock (Q121): `decided_at` is
        `at` (default now, UTC) and `expires_at` follows from it. The report must still be
        there: a report the expiry purge deleted a moment ago raises `ReportGoneError`, so the
        caller's whole transaction (an approval's security writes included) rolls back. It is
        approved with a new clock, or deleted, never half of each (lane DEL, A04)."""
        decided_at = at or _utc_now()
        # Through the guard like every other bulk update, though ReportModel
        # itself carries no encrypted column: the rule is "all Query.update()
        # passes the identity check", with no per-model exceptions to
        # remember. It is a set intersection, and it already covers this
        # table if it ever gains an identity column.
        changed = checked_update(
            self._session.query(ReportModel).filter(
                ReportModel.report_id == report_id
            ),
            {
                "status": status.value,
                "updated_at": datetime.now(),
                "decided_at": _to_stored(decided_at),
                "expires_at": _to_stored(expires_at_for(status, decided_at)),
            },
            synchronize_session="fetch",
        )
        if changed != 1:
            raise ReportGoneError(report_id)
        self._session.flush()

    def mark_approved(self, report_id: str, at: datetime | None = None) -> None:
        self._decide(report_id, ReportStatus.APPROVED, at)

    def mark_declined(self, report_id: str, at: datetime | None = None) -> None:
        # Wave 3 (W-C, R2 debt): the records stay, so a declined report can still be read.
        # They never reach a security: ApproveReport refuses a report that is not Pending.
        self._decide(report_id, ReportStatus.DECLINED, at)

    def mark_reverted(self, report_id: str, at: datetime | None = None) -> None:
        """KCH-244: undo an APPROVED report. Same path as mark_approved -- a
        `checked_update` set-intersection identity check, records left
        untouched (a reverted report keeps its records, since
        UndoApprovedReport reads them again from `report.records` on the way
        in and a re-approve is never offered after a revert)."""
        self._decide(report_id, ReportStatus.REVERTED, at)

    def delete(self, report_id: str, expected_version: int) -> bool:
        """Delete the report and its records for good (lane DEL, Q117), only when its stored
        version is `expected_version` (else `StaleVersionError`). False when there is no such
        report. Securities are not touched (Q119)."""
        model = self._session.query(ReportModel).filter(ReportModel.report_id == report_id).first()
        if model is None:
            return False
        self._delete_counted(model, expected_version)
        return True

    def expired_report_ids(self, now: datetime) -> list[str]:
        """The ids of every report whose `expires_at` is at or before `now` (oldest first)."""
        rows = (
            self._session.query(ReportModel.report_id)
            .filter(ReportModel.expires_at.isnot(None), ReportModel.expires_at <= _to_stored(now))
            .order_by(ReportModel.expires_at, ReportModel.id)
            .all()
        )
        return [row[0] for row in rows]

    def delete_if_expired(self, report_id: str, now: datetime) -> bool:
        """Delete the report when it has expired by `now`, read and deleted in this
        transaction. A report decided since `expired_report_ids` ran has a new clock and is
        kept: the DELETE is guarded by the version that was read, so a decision that lands in
        between wins and this returns False."""
        model = self._session.query(ReportModel).filter(ReportModel.report_id == report_id).first()
        if model is None or model.expires_at is None or model.expires_at > _to_stored(now):
            return False
        self._delete_counted(model, model.row_version)
        return True

    def _delete_counted(self, model: ReportModel, expected_version: int) -> None:
        """Delete the report (records by the cascade) and, for a decided AGENT report, keep its
        decision in `agent_decision_tally` in the same transaction: the agent's approval rate
        stays all-time after a purge (N2). A stale version raises before anything is counted."""
        outcome = _agent_outcome(model)
        compare_and_delete(self._session, model, expected_version)
        if outcome is None:
            return
        tally = self._session.get(AgentDecisionTallyModel, outcome)
        if tally is None:
            self._session.add(AgentDecisionTallyModel(outcome=outcome, reports=1))
        else:
            tally.reports += 1
        self._session.flush()

    def get_pending_reference_ids(self, mode: CalculationMode | None = None) -> set[str]:
        """Get all reference_ids from pending report records.

        Filters out NULL: a CREATE-mode record (KCH-242) has no reference_id
        until its proposal is approved, and a `None` in this set would make
        DeleteSecurity's `reference_id in pending_refs` membership check
        meaningless noise rather than a real "security is in a pending report"
        signal.
        """
        query = (
            self._session.query(ReportRecordModel.reference_id)
            .join(ReportModel, ReportRecordModel.report_id == ReportModel.report_id)
            .filter(ReportModel.status == ReportStatus.PENDING.value)
            .filter(ReportRecordModel.reference_id.isnot(None))
        )
        if mode is not None:
            query = query.filter(ReportModel.report_mode == mode.value)
        return {m[0] for m in query.all()}

    def assign_reference_id(self, record_id: int, ref_id: str) -> None:
        """Attach a freshly minted reference_id to a CREATE-mode record
        (KCH-242), once ApproveReport has staged the security it names.

        Goes through the ORM attribute, not a bulk `Query.update()`:
        `reference_id` is not an identity column (no `_bidx` companion), so
        there is no blind-index sync to worry about, but assigning the
        attribute is still the natural, auditable way to touch a single
        already-loaded row.
        """
        record = self._session.query(ReportRecordModel).get(record_id)
        if record is None:
            raise ValueError(f"report record not found: {record_id}")
        record.reference_id = ref_id
        self._session.flush()

    def update_record(
        self, record_id: int, updates: dict, expected_version: int | None = None
    ) -> ReportRecordModel | None:
        """Update a specific report record by its primary key.

        `expected_version` (Q43): when given, the write lands only if the stored
        `row_version` equals it, else `StaleVersionError` carries the current one."""
        record = self._session.query(ReportRecordModel).get(record_id)
        if record is None:
            return None

        def apply() -> None:
            for key, value in updates.items():
                setattr(record, key, value)

        if expected_version is None:
            apply()
            self._session.flush()
        else:
            compare_and_swap(self._session, record, expected_version, apply)
        return record

    def get_record_by_id(self, record_id: int) -> ReportRecordModel | None:
        return self._session.query(ReportRecordModel).get(record_id)
