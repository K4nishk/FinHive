"""Wave 3, lane W-L: the seams under the security write routes.

- `delete` with `expected_version` (compare-and-delete): stale, gone, and a lost race;
- `DeleteSecurity`: the desktop's refusal of a security in a pending report is unchanged, the API's
  `allow_pending` lifts it, and a deleted id is held in the month's counter (R4.1);
- `UpdateSecurity` and `ExtendSecurity`: the strict rules are off for the desktop's call;
- `ProposeSecurityDeletion` and `ProposeBulkExtend`: the reports they write.
The routes themselves are in tests/api/test_api_security_writes.py.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.dtos.security_dto import (
    ExtendSecurityDTO,
    PaidOffRequestDTO,
    SecurityUpdateDTO,
)
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.security_errors import (
    NoDueDateToExtend,
    SecurityInPendingReport,
    SecurityNotActive,
    SecurityNotFound,
)
from loan_manager.application.use_cases.securities.delete_security import (
    DeleteSecurity,
    hold_reference_id,
)
from loan_manager.application.use_cases.securities.extend_security import ExtendSecurity
from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff
from loan_manager.application.use_cases.securities.propose_bulk_extend import ProposeBulkExtend
from loan_manager.application.use_cases.securities.propose_security_deletion import (
    ProposeSecurityDeletion,
)
from loan_manager.application.use_cases.securities.update_security import UpdateSecurity
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    SecurityStatus,
)
from loan_manager.infrastructure.database.models import (
    Base,
    ReportMetaModel,
    SecurityMetaModel,
    SecurityModel,
)
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.database.versioning import compare_and_delete
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

REF = "2026_03_007"
TODAY = date(2026, 5, 15)


@pytest.fixture
def factory(tmp_path):
    engine = create_sqlite_engine(tmp_path / "writes.db")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def uow_factory(factory):
    return lambda: SqlAlchemyUnitOfWork(factory())


def _security(ref=REF, due=date(2026, 9, 1), active=True, status=SecurityStatus.ACTIVE) -> Security:
    now = datetime(2026, 3, 1)
    return Security(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name="borrower",
        borrower_group="bg1",
        depositor_name="depositor",
        depositor_group="dg1",
        amount=Money(120000),
        giving_date=date(2026, 3, 1),
        due_period=6,
        due_date=due,
        status=status,
        is_active=active,
        created_at=now,
        updated_at=now,
    )


def seed(uow_factory, *securities: Security) -> None:
    with uow_factory() as uow:
        for security in securities:
            uow.securities.add(security)
        uow.commit()


def stored_refs(factory) -> list[str]:
    with factory() as session:
        return list(
            session.execute(select(SecurityModel.reference_id).order_by(SecurityModel.id)).scalars()
        )


def counter(factory, key="2026_03"):
    with factory() as session:
        return session.execute(
            select(SecurityMetaModel.last_order).where(SecurityMetaModel.year_month == key)
        ).scalar_one_or_none()


# ---- compare-and-delete ---------------------------------------------------------------------


def test_a_delete_naming_an_old_version_is_refused_and_removes_nothing(factory, uow_factory):
    seed(uow_factory, _security())
    with uow_factory() as uow:
        security = uow.securities.get_by_reference_id(REF)
        security.amount = Money(1)
        uow.securities.update(security)  # now version 2
        uow.commit()

    with uow_factory() as uow, pytest.raises(StaleVersionError) as stale:
        uow.securities.delete(REF, expected_version=1)

    assert stale.value.current_version == 2
    assert stored_refs(factory) == [REF]


def test_a_delete_naming_the_current_version_removes_the_security(factory, uow_factory):
    seed(uow_factory, _security())

    with uow_factory() as uow:
        uow.securities.delete(REF, expected_version=1)
        uow.commit()

    assert stored_refs(factory) == []


def test_a_delete_of_a_security_that_is_gone_names_version_zero_when_a_version_was_given(
    factory, uow_factory
):
    with uow_factory() as uow, pytest.raises(StaleVersionError) as gone:
        uow.securities.delete(REF, expected_version=1)

    assert gone.value.current_version == 0


def test_an_unversioned_delete_of_a_missing_security_is_still_a_quiet_no_op(uow_factory):
    with uow_factory() as uow:
        uow.securities.delete(REF)  # the desktop's call: unchanged


def test_a_delete_that_loses_a_race_after_the_check_is_refused_with_the_new_version(
    factory, uow_factory
):
    """The check passes on what this session read; another writer commits before our DELETE.
    The DELETE itself is guarded (`WHERE row_version = <read>`) and matches no row."""
    seed(uow_factory, _security())
    session = factory()
    model = session.execute(
        select(SecurityModel).where(SecurityModel.reference_id == REF)
    ).scalar_one()
    with uow_factory() as rival:
        rival.securities.set_inactive(REF)
        rival.commit()

    with pytest.raises(StaleVersionError) as stale:
        compare_and_delete(session, model, 1)

    assert stale.value.current_version == 2
    assert stored_refs(factory) == [REF]
    session.close()


def test_a_delete_that_loses_a_race_to_another_delete_names_version_zero(factory, uow_factory):
    seed(uow_factory, _security())
    session = factory()
    model = session.execute(
        select(SecurityModel).where(SecurityModel.reference_id == REF)
    ).scalar_one()
    with uow_factory() as rival:
        rival.securities.delete(REF)
        rival.commit()

    with pytest.raises(StaleVersionError) as stale:
        compare_and_delete(session, model, 1)

    assert stale.value.current_version == 0
    session.close()


# ---- DeleteSecurity -----------------------------------------------------------------------------


def _pending_paidoff(uow_factory, ref=REF):
    MarkPaidOff(uow_factory, EventBus()).execute(
        ref,
        PaidOffRequestDTO(
            paidoff_date=date(2026, 9, 5), interest_rate=Decimal("12"), commission_rate=Decimal("0")
        ),
    )


def test_the_desktops_delete_still_refuses_a_security_in_a_pending_report(factory, uow_factory):
    seed(uow_factory, _security())
    _pending_paidoff(uow_factory)

    with pytest.raises(SecurityInPendingReport):
        DeleteSecurity(uow_factory).execute(REF)

    assert stored_refs(factory) == [REF]


def test_the_refusal_is_still_a_value_error_for_the_desktop(uow_factory):
    seed(uow_factory, _security())
    _pending_paidoff(uow_factory)

    with pytest.raises(ValueError, match="pending report"):
        DeleteSecurity(uow_factory).execute(REF)


def test_allow_pending_deletes_a_security_that_a_pending_report_names(factory, uow_factory):
    seed(uow_factory, _security())
    _pending_paidoff(uow_factory)

    DeleteSecurity(uow_factory).execute(REF, allow_pending=True)

    assert stored_refs(factory) == []


def test_delete_of_a_missing_security_is_security_not_found(uow_factory):
    with pytest.raises(SecurityNotFound):
        DeleteSecurity(uow_factory).execute(REF)


def test_deleting_a_security_holds_its_order_in_the_months_counter(factory, uow_factory):
    seed(uow_factory, _security())  # added through the repository: the counter was never raised
    assert counter(factory) is None

    DeleteSecurity(uow_factory).execute(REF)

    assert counter(factory) == 7


def test_deleting_a_security_never_lowers_a_counter_that_is_ahead(factory, uow_factory):
    seed(uow_factory, _security())
    with uow_factory() as uow:
        uow.security_meta.set_last_order("2026_03", 40)
        uow.commit()

    DeleteSecurity(uow_factory).execute(REF)

    assert counter(factory) == 40


def test_a_reference_id_that_is_not_a_minted_one_holds_no_counter(uow_factory):
    with uow_factory() as uow:
        hold_reference_id(uow, "not-a-ref")  # no error, nothing to hold


# ---- UpdateSecurity and ExtendSecurity: the desktop's call is unchanged --------------------------


def test_update_without_strict_still_accepts_paidoff_and_an_archived_security(factory, uow_factory):
    seed(
        uow_factory,
        _security(due=None, status=SecurityStatus.OVERDUE),
        _security(ref="2026_03_008", active=False),
    )

    first = UpdateSecurity(uow_factory, FixedClock(TODAY)).execute(
        REF, SecurityUpdateDTO(status=SecurityStatus.PAIDOFF)
    )
    second = UpdateSecurity(uow_factory, FixedClock(TODAY)).execute(
        "2026_03_008", SecurityUpdateDTO(amount=5)
    )

    assert first.status == SecurityStatus.PAIDOFF and second.amount == 5


def test_strict_update_refuses_an_archived_security(uow_factory):
    seed(uow_factory, _security(active=False))

    with pytest.raises(SecurityNotActive):
        UpdateSecurity(uow_factory, FixedClock(TODAY)).execute(
            REF, SecurityUpdateDTO(amount=5), strict=True
        )


def test_update_with_a_stale_version_is_refused_before_any_rule(uow_factory):
    seed(uow_factory, _security())

    with pytest.raises(StaleVersionError) as stale:
        UpdateSecurity(uow_factory, FixedClock(TODAY)).execute(
            REF, SecurityUpdateDTO(status=SecurityStatus.PAIDOFF), 9, strict=True
        )

    assert stale.value.current_version == 1


def _racing(uow_factory):
    """Units of work that lose a race: right after the security is read, a rival commits to it
    (version 2), so the use case's own pre-check passes and only the guarded UPDATE can refuse."""

    def make():
        uow = uow_factory()
        real_read = uow.securities.get_by_reference_id

        def read(ref):
            security = real_read(ref)
            with uow_factory() as rival:
                rival.securities.set_inactive(ref)
                rival.commit()
            return security

        uow.securities.get_by_reference_id = read
        return uow

    return make


def test_an_edit_that_loses_a_race_after_the_read_is_a_stale_version_not_a_lost_update(
    factory, uow_factory
):
    seed(uow_factory, _security())

    with pytest.raises(StaleVersionError) as stale:
        UpdateSecurity(_racing(uow_factory), FixedClock(TODAY)).execute(
            REF, SecurityUpdateDTO(amount=5), 1, strict=False
        )

    assert stale.value.current_version == 2
    with factory() as session:
        assert session.execute(select(SecurityModel.amount)).scalar_one() == 120000


def test_an_extend_that_loses_a_race_after_the_read_is_a_stale_version(factory, uow_factory):
    seed(uow_factory, _security())

    with pytest.raises(StaleVersionError) as stale:
        ExtendSecurity(_racing(uow_factory), EventBus(), FixedClock(TODAY)).execute(
            REF, ExtendSecurityDTO(extension_period=1), 1
        )

    assert stale.value.current_version == 2
    with factory() as session:
        assert session.execute(select(SecurityModel.due_date)).scalar_one() == date(2026, 9, 1)


def test_extend_without_strict_ignores_a_new_due_date_for_a_dated_security(uow_factory):
    seed(uow_factory, _security())

    out = ExtendSecurity(uow_factory, EventBus(), FixedClock(TODAY)).execute(
        REF, ExtendSecurityDTO(extension_period=1, new_due_date=date(2030, 1, 1))
    )

    assert out.due_date == date(2026, 10, 1)


# ---- the reports the proposals write --------------------------------------------------------


def test_a_security_deletion_proposal_writes_a_delete_report_and_touches_no_security(
    factory, uow_factory
):
    seed(uow_factory, _security(), _security(ref="2026_03_008"))

    report = ProposeSecurityDeletion(uow_factory, EventBus()).execute([REF, "2026_03_008", REF])

    assert report.report_mode == CalculationMode.DELETE
    assert [r.reference_id for r in report.records] == [REF, "2026_03_008"]
    assert [r.interest_amount for r in report.records] == [None, None]
    assert stored_refs(factory) == [REF, "2026_03_008"]


def test_a_security_deletion_proposal_for_a_missing_security_writes_no_report(uow_factory):
    seed(uow_factory, _security())

    with pytest.raises(SecurityNotFound):
        ProposeSecurityDeletion(uow_factory, EventBus()).execute([REF, "2026_03_999"])

    with uow_factory() as uow:
        assert uow.reports.get_all_pending() == []


def test_a_bulk_extend_proposal_figures_the_interest_and_the_new_dates(uow_factory):
    seed(uow_factory, _security())

    report = ProposeBulkExtend(uow_factory, EventBus()).execute(
        [REF],
        extension_period=3,
        unit=ExtensionPeriodUnit.MONTHS,
        interest_rate=Decimal("12"),
        commission_rate=Decimal("6"),
        tds_flag=True,
    )

    (rec,) = report.records
    assert report.report_mode == CalculationMode.MONTHLY
    assert (rec.post_extension_giving_date, rec.post_extension_due_date) == (
        date(2026, 9, 1),
        date(2026, 12, 1),
    )
    assert str(rec.interest_amount) == "3600.00"  # 120000 x 12% x 3 / 12
    assert str(rec.commission_amount) == "1800.00"
    assert str(rec.tds_amount) == "360.00" and str(rec.chq_amount) == "3240.00"
    assert (rec.borrower_group, rec.due_period) == ("bg1", 6)


def test_a_bulk_extend_proposal_refuses_a_security_with_no_due_date_and_writes_no_report(
    uow_factory,
):
    seed(
        uow_factory,
        _security(),
        _security(ref="2026_03_008", due=None, status=SecurityStatus.OVERDUE),
    )

    with pytest.raises(NoDueDateToExtend):
        ProposeBulkExtend(uow_factory, EventBus()).execute(
            [REF, "2026_03_008"],
            extension_period=1,
            unit=ExtensionPeriodUnit.MONTHS,
            interest_rate=Decimal("12"),
        )

    with uow_factory() as uow:
        assert uow.reports.get_all_pending() == []


# ---- review of 201119a ------------------------------------------------------------------------


def test_the_hold_raises_a_counter_that_is_behind_but_not_empty(factory, uow_factory):
    """N1: the month's counter lags (2) and the ledger runs ahead of it (3 to 5). Deleting the
    last security holds its order, so the id is not minted again."""
    with uow_factory() as uow:
        uow.security_meta.set_last_order("2026_03", 2)
        uow.commit()
    seed(uow_factory, _security("2026_03_003"), _security("2026_03_004"), _security("2026_03_005"))

    DeleteSecurity(uow_factory).execute("2026_03_005")

    assert counter(factory) == 5


def test_the_counter_only_ever_goes_up(factory, uow_factory):
    """S3: `raise_last_order` makes a missing counter, raises a lower one and leaves a higher
    or an equal one alone."""
    with uow_factory() as uow:
        uow.security_meta.raise_last_order("2026_03", 4)
        uow.commit()
    assert counter(factory) == 4

    for order, expected in ((3, 4), (4, 4), (9, 9)):
        with uow_factory() as uow:
            uow.security_meta.raise_last_order("2026_03", order)
            uow.commit()
        assert counter(factory) == expected


def _racing_delete(uow_factory):
    """Units of work that lose a race to a DELETE: right after the security is read, a rival
    deletes it. The use case's version check passes; the write finds the row gone."""

    def make():
        uow = uow_factory()
        real_read = uow.securities.get_by_reference_id

        def read(ref):
            security = real_read(ref)
            with uow_factory() as rival:
                rival.securities.delete(ref)
                rival.commit()
            return security

        uow.securities.get_by_reference_id = read
        return uow

    return make


def test_an_edit_that_loses_a_race_to_a_delete_is_a_stale_version_naming_zero(
    factory, uow_factory
):
    """S5: the PATCH finds its security gone at the write. With a version named that is a conflict
    (current version 0), the same answer a DELETE gives, not `SecurityNotFoundError`."""
    seed(uow_factory, _security())

    with pytest.raises(StaleVersionError) as stale:
        UpdateSecurity(_racing_delete(uow_factory), FixedClock(TODAY)).execute(
            REF, SecurityUpdateDTO(amount=5), 1, strict=True
        )

    assert stale.value.current_version == 0
    assert stored_refs(factory) == []


def test_an_extend_that_loses_a_race_to_a_delete_is_a_stale_version_naming_zero(
    factory, uow_factory
):
    seed(uow_factory, _security())

    with pytest.raises(StaleVersionError) as stale:
        ExtendSecurity(_racing_delete(uow_factory), EventBus(), FixedClock(TODAY)).execute(
            REF, ExtendSecurityDTO(extension_period=1), 1
        )

    assert stale.value.current_version == 0


def test_an_unversioned_edit_that_loses_a_race_to_a_delete_is_still_security_not_found(
    uow_factory,
):
    """The desktop names no version: its old 'changed or removed' answer is unchanged."""
    from loan_manager.domain.repositories.security_repository import SecurityNotFoundError

    seed(uow_factory, _security())

    with pytest.raises(SecurityNotFoundError):
        UpdateSecurity(_racing_delete(uow_factory), FixedClock(TODAY)).execute(
            REF, SecurityUpdateDTO(amount=5)
        )


def test_the_desktops_delete_still_takes_an_archived_security(factory, uow_factory):
    """S4 (Q50): only the API refuses an archived security; the desktop's call is as before."""
    seed(uow_factory, _security(active=False, status=SecurityStatus.PAIDOFF))

    DeleteSecurity(uow_factory).execute(REF)

    assert stored_refs(factory) == []


def test_a_delete_refusing_archived_securities_refuses_one_and_removes_nothing(
    factory, uow_factory
):
    seed(uow_factory, _security(active=False, status=SecurityStatus.PAIDOFF))

    with pytest.raises(SecurityNotActive):
        DeleteSecurity(uow_factory).execute(REF, 1, allow_pending=True, refuse_archived=True)

    assert stored_refs(factory) == [REF]


def test_a_deletion_proposal_refusing_archived_securities_writes_no_report(uow_factory):
    seed(
        uow_factory,
        _security(),
        _security(ref="2026_03_008", active=False, status=SecurityStatus.PAIDOFF),
    )

    with pytest.raises(SecurityNotActive):
        ProposeSecurityDeletion(uow_factory, EventBus()).execute(
            [REF, "2026_03_008"], refuse_archived=True
        )

    with uow_factory() as uow:
        assert uow.reports.get_all_pending() == []


def _bypass_pending_check(uow_factory, ref=REF):
    """A second paid-off report for `ref`, made the way the old API could (two requests at once)."""
    from loan_manager.application.dtos.report_dto import GenerateReportDTO, ReportRecordDTO
    from loan_manager.application.use_cases.reports.generate_report import GenerateReport
    from loan_manager.domain.value_objects.status import ReportActor

    rec = ReportRecordDTO(
        id=None, report_id="", reference_id=ref, borrower_name="borrower",
        depositor_name="depositor", depositor_group="dg1", amount=120000,
        giving_date=date(2026, 3, 1), due_date=date(2026, 9, 1), extension_period=-10,
        extension_period_unit=ExtensionPeriodUnit.DAYS, interest_rate=Decimal("12"),
        commission_rate=Decimal("0"), tds_flag=False, interest_amount=Decimal("1"),
        commission_amount=Decimal("0"), tds_amount=Decimal("0"), chq_amount=Decimal("1"),
        post_extension_giving_date=None, post_extension_due_date=None,
        paidoff_date=date(2026, 8, 22),
    )  # fmt: skip
    return GenerateReport(uow_factory, EventBus()).execute(
        GenerateReportDTO(mode=CalculationMode.PAIDOFF, records=[rec], actor=ReportActor.FORM)
    )


def test_approving_a_second_paid_off_report_for_an_archived_security_writes_no_second_history_row(
    factory, uow_factory
):
    """S1: even when two paid-off reports name one security, the security is archived once."""
    from loan_manager.application.use_cases.reports.approve_report import ApproveReport
    from loan_manager.infrastructure.database.models import SecurityHistoryModel
    from loan_manager.infrastructure.recovery.backup_service import BackupService
    from loan_manager.infrastructure.recovery.recovery_service import RecoveryService

    seed(uow_factory, _security())
    first = _bypass_pending_check(uow_factory)
    second = _bypass_pending_check(uow_factory)
    recovery, backup = RecoveryService(), BackupService()
    recovery.write = lambda op, data: None
    recovery.clear = lambda: None
    backup.create_backup = lambda: None
    approve = ApproveReport(uow_factory, recovery, backup, EventBus(), clock=FixedClock(TODAY))

    approve.execute(first.report_id, force=True)
    approve.execute(second.report_id, force=True)

    with factory() as session:
        rows = session.query(SecurityHistoryModel).filter_by(reference_id=REF).count()
    assert rows == 1


def test_a_report_id_that_collides_is_retried_with_the_next_one(factory, uow_factory):
    """S1 (Postgres path): a report id minted from a stale counter is a unique violation; the
    request tries again from a fresh unit of work and takes the next id."""
    from loan_manager.application.dtos.report_dto import GenerateReportDTO
    from loan_manager.application.use_cases.reports.generate_report import GenerateReport
    from loan_manager.domain.value_objects.status import ReportActor

    seed(uow_factory, _security())
    taken = _bypass_pending_check(uow_factory)  # report 001 of today, counter set to 1
    with factory() as session:  # the counter lags: another writer's commit is not seen yet
        session.query(ReportMetaModel).delete()
        session.commit()
    rec = taken.records[0]

    out = GenerateReport(uow_factory, EventBus()).execute(
        GenerateReportDTO(
            mode=CalculationMode.PAIDOFF, records=[rec], actor=ReportActor.FORM
        )
    )

    assert out.report_id != taken.report_id and out.report_id > taken.report_id


def test_two_paid_offs_for_one_security_at_once_make_one_report(factory, uow_factory):
    """S1: the pending check and the report id run under the write lock. Request 1 is held
    after its check; request 2 starts. Request 2 must wait for request 1 and then be refused."""
    import threading

    from loan_manager.application.security_errors import PaidoffAlreadyPending
    from loan_manager.infrastructure.repositories import sqlalchemy_report_repo as report_repo

    seed(uow_factory, _security())
    real = report_repo.SqlAlchemyReportRepository.get_all_pending
    reached, release = threading.Event(), threading.Event()

    def pending_then_wait(self):
        out = real(self)
        if threading.current_thread().name == "first" and not reached.is_set():
            reached.set()
            release.wait(10)
        return out

    report_repo.SqlAlchemyReportRepository.get_all_pending = pending_then_wait
    results: dict[str, object] = {}

    def run(name):
        try:
            MarkPaidOff(uow_factory, EventBus()).execute(
                REF,
                PaidOffRequestDTO(
                    paidoff_date=date(2026, 8, 22),
                    interest_rate=Decimal("12"),
                    commission_rate=Decimal("0"),
                ),
            )
            results[name] = "made"
        except PaidoffAlreadyPending:
            results[name] = "refused"

    try:
        first = threading.Thread(target=run, args=("first",), name="first")
        second = threading.Thread(target=run, args=("second",), name="second")
        first.start()
        assert reached.wait(10)
        second.start()
        second.join(0.5)  # unlocked, the second finishes here and makes a duplicate report
        release.set()
        first.join(20)
        second.join(20)
    finally:
        report_repo.SqlAlchemyReportRepository.get_all_pending = real

    assert results == {"first": "made", "second": "refused"}
    with uow_factory() as uow:
        assert len(uow.reports.get_all_pending()) == 1
