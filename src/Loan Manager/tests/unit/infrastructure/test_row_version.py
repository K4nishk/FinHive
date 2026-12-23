"""Wave 3, lane W0 (KCH-121, decision Q43): every write path raises `row_version` by 1.

One test per write path of `securities`, `reports` and `report_records`: the ORM updates of the
repositories, the bulk `Query.update()` paths (all through `checked_update`) and the use cases
that reach them. Plus compare-and-swap: a write that names a version lands only on that version.
The version is read back with a column select, so it is what the DATABASE holds, never what a
session's identity map remembers.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.dtos.report_dto import ReportRecordUpdateDTO
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
from loan_manager.application.use_cases.data.import_securities import ImportSecurities
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.get_reports import UpdateReportRecord
from loan_manager.application.use_cases.securities.recompute_statuses import RecomputeAllStatuses
from loan_manager.domain.entities.report import Report, ReportRecord
from loan_manager.domain.entities.security import Security
from loan_manager.domain.repositories.security_repository import SecurityNotFoundError
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.report_id import ReportId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportStatus,
    SecurityStatus,
)
from loan_manager.infrastructure.csv.import_service import CsvImportService
from loan_manager.infrastructure.database.blind_index_sync import checked_update
from loan_manager.infrastructure.database.models import (
    Base,
    ReportModel,
    ReportRecordModel,
    SecurityModel,
)
from loan_manager.infrastructure.database.session import create_sqlite_engine
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.database.versioning import compare_and_swap
from loan_manager.infrastructure.recovery.backup_service import BackupService
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

REF = "2026_03_001"
RPT = "RPT_20260315_001"


@pytest.fixture
def factory(tmp_path):
    """Real SQLite file with the app's engine settings, so two sessions can race."""
    engine = create_sqlite_engine(tmp_path / "versions.db")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def uow_factory(factory):
    return lambda: SqlAlchemyUnitOfWork(factory())


def _security(
    ref: str = REF, status: SecurityStatus = SecurityStatus.ACTIVE, giving=date(2026, 1, 1)
) -> Security:
    now = datetime(2026, 3, 1)
    return Security(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name="borrower",
        borrower_group="bg1",
        depositor_name="depositor",
        depositor_group="dg1",
        amount=Money(10000),
        giving_date=giving,
        due_period=None,
        due_date=date(2026, 4, 1),
        status=status,
        is_active=True,
        created_at=now,
        updated_at=now,
    )


def _record(rid: str = RPT, ref: str = REF) -> ReportRecord:
    return ReportRecord(
        id=None,
        report_id=rid,
        reference_id=ref,
        borrower_name="borrower",
        depositor_name="depositor",
        depositor_group="dg1",
        amount=10000,
        giving_date=date(2026, 1, 1),
        due_date=date(2026, 4, 1),
        extension_period=3,
        extension_period_unit=ExtensionPeriodUnit.MONTHS,
        interest_rate=Decimal("12"),
        commission_rate=Decimal("6"),
        tds_flag=False,
        interest_amount=Decimal("300.00"),
        commission_amount=Decimal("150.00"),
        tds_amount=Decimal("0.00"),
        chq_amount=Decimal("300.00"),
        post_extension_giving_date=date(2026, 4, 1),
        post_extension_due_date=date(2026, 7, 1),
        paidoff_date=None,
    )


def _report(rid: str = RPT, actor: ReportActor = ReportActor.FORM) -> Report:
    now = datetime(2026, 3, 15)
    return Report(
        id=None,
        report_id=ReportId(rid),
        report_mode=CalculationMode.MONTHLY,
        status=ReportStatus.PENDING,
        records=[_record(rid)],
        created_at=now,
        updated_at=now,
        actor=actor,
    )


def _seed_security(uow_factory, **kw) -> None:
    with uow_factory() as uow:
        uow.securities.add(_security(**kw))
        uow.commit()


def _seed_report(uow_factory, actor: ReportActor = ReportActor.FORM) -> None:
    with uow_factory() as uow:
        uow.reports.save(_report(actor=actor))
        uow.commit()


def security_version(factory, ref: str = REF) -> int:
    with factory() as session:
        return session.execute(
            select(SecurityModel.row_version).where(SecurityModel.reference_id == ref)
        ).scalar_one()


def report_version(factory, rid: str = RPT) -> int:
    with factory() as session:
        return session.execute(
            select(ReportModel.row_version).where(ReportModel.report_id == rid)
        ).scalar_one()


def record_versions(factory, rid: str = RPT) -> list[int]:
    with factory() as session:
        return list(
            session.execute(
                select(ReportRecordModel.row_version)
                .where(ReportRecordModel.report_id == rid)
                .order_by(ReportRecordModel.id)
            ).scalars()
        )


# --- securities ----------------------------------------------------------------------------


def test_a_new_security_starts_at_version_1(factory, uow_factory):
    _seed_security(uow_factory)

    assert security_version(factory) == 1


def test_a_security_update_raises_its_version_by_one(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        security = uow.securities.get_by_reference_id(REF)
        security.amount = Money(20000)
        security.updated_at = datetime(2026, 3, 2)
        saved = uow.securities.update(security)
        uow.commit()

    assert security_version(factory) == 2
    assert saved.row_version == 2  # the entity it returns carries the new version


def test_a_security_replace_raises_its_version_by_one(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        security = uow.securities.get_by_reference_id(REF)
        security.borrower_name = "someone else"
        security.updated_at = datetime(2026, 3, 2)
        uow.securities.replace(REF, security)
        uow.commit()

    assert security_version(factory) == 2


def test_bulk_update_status_raises_the_version_by_one(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        uow.securities.bulk_update_status([(REF, SecurityStatus.OVERDUE)])
        uow.commit()

    assert security_version(factory) == 2


def test_bulk_update_dates_raises_the_version_by_one(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        uow.securities.bulk_update_dates(
            [{"reference_id": REF, "giving_date": date(2026, 4, 1), "due_date": date(2026, 7, 1)}]
        )
        uow.commit()

    assert security_version(factory) == 2


def test_set_inactive_raises_the_version_by_one(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        uow.securities.set_inactive(REF)
        uow.commit()

    assert security_version(factory) == 2


def test_recompute_all_statuses_raises_the_version_of_every_security_it_changes(
    factory, uow_factory
):
    _seed_security(uow_factory, ref="2026_03_001", status=SecurityStatus.PENDING)  # stored wrong
    _seed_security(uow_factory, ref="2026_03_002", status=SecurityStatus.ACTIVE)  # already right

    changed = RecomputeAllStatuses(uow_factory, FixedClock(date(2026, 3, 1))).execute()

    assert changed == 1
    assert security_version(factory, "2026_03_001") == 2
    assert security_version(factory, "2026_03_002") == 1  # untouched: no write, no bump


def test_an_import_overwrite_raises_the_version_of_the_security_it_replaces(factory, uow_factory):
    header = (
        "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,"
        "due_date,reference_id\n"
    )
    first = SpreadsheetSource("a.csv", (header + "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,"
                                        "2026_01_001\n").encode())
    again = SpreadsheetSource("b.csv", (header + "alice,bg1,99000,2026-01-15,dan,dg1,2026-04-15,"
                                        "2026_01_001\n").encode())
    use_case = ImportSecurities(uow_factory, CsvImportService(), FixedClock(date(2026, 3, 1)))
    use_case.commit(first)
    assert security_version(factory, "2026_01_001") == 1
    overwrites = use_case.preview(again).overwrite_ids

    use_case.commit(again, approved_overwrites=overwrites)

    assert security_version(factory, "2026_01_001") == 2


def test_the_legacy_csv_migration_overwrite_raises_the_version(factory, tmp_path):
    from loan_manager.infrastructure.migrations.csv_to_sqlite import CsvToSqliteMigration

    csv_path = tmp_path / "loans.csv"
    csv_path.write_text(
        "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,"
        "due_date,reference_id\n"
        "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,2026_01_001\n"
    )
    with factory() as session:
        migration = CsvToSqliteMigration(session)
        migration._migrate_securities(csv_path)
        session.commit()
        assert security_version(factory, "2026_01_001") == 1

        inserted, updated, _errors = migration._migrate_securities(csv_path)  # imported data wins
        session.commit()

    assert (inserted, updated) == (0, 1)
    assert security_version(factory, "2026_01_001") == 2


def test_a_bulk_update_may_not_set_the_version_itself(factory):
    with factory() as session, pytest.raises(ValueError, match="row_version"):
        checked_update(
            session.query(SecurityModel).filter(SecurityModel.reference_id == REF),
            {"row_version": 9},
        )


# --- reports and their records --------------------------------------------------------


def test_a_new_report_and_its_records_start_at_version_1(factory, uow_factory):
    _seed_report(uow_factory)

    assert report_version(factory) == 1
    assert record_versions(factory) == [1]


def test_approving_a_report_raises_the_report_version_by_one(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        uow.reports.mark_approved(RPT)
        uow.commit()

    assert report_version(factory) == 2
    assert record_versions(factory) == [1]  # the records were not written


def test_reverting_a_report_raises_the_report_version_by_one(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        uow.reports.mark_reverted(RPT)
        uow.commit()

    assert report_version(factory) == 2


def test_declining_a_report_raises_the_report_version_by_one(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        uow.reports.mark_declined(RPT)
        uow.commit()

    assert report_version(factory) == 2


def test_assigning_a_reference_id_raises_the_record_version_by_one(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        record_id = uow.reports.get_by_report_id(RPT).records[0].id
        uow.reports.assign_reference_id(record_id, "2026_09_001")
        uow.commit()

    assert record_versions(factory) == [2]


def test_updating_a_record_through_the_repository_raises_its_version_by_one(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        record_id = uow.reports.get_by_report_id(RPT).records[0].id
        uow.reports.update_record(record_id, {"extension_period": 6})
        uow.commit()

    assert record_versions(factory) == [2]


def test_editing_a_record_raises_the_record_and_the_report_version(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        report = uow.reports.get_by_report_id(RPT)
        record_id = report.records[0].id

    dto = UpdateReportRecord(uow_factory).execute(
        RPT, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("24"))
    )

    assert record_versions(factory) == [2]
    assert report_version(factory) == 2
    assert dto.row_version == 2  # the DTO it returns says so


def test_an_edit_of_an_agent_proposal_raises_the_report_version_per_write(factory, uow_factory):
    """`updated_at` and the `owner_edited` flag are two bulk updates, so two bumps: the version
    counts writes, and a client that read before either is stale after both."""
    _seed_report(uow_factory, actor=ReportActor.AGENT)
    with uow_factory() as uow:
        record_id = uow.reports.get_by_report_id(RPT).records[0].id

    UpdateReportRecord(uow_factory).execute(
        RPT, record_id, ReportRecordUpdateDTO(interest_rate=Decimal("24"))
    )

    assert report_version(factory) == 3


def test_approve_report_raises_the_versions_of_the_security_and_the_report(factory, uow_factory):
    _seed_security(uow_factory)
    _seed_report(uow_factory)

    recovery = RecoveryService()
    recovery.write = lambda *a, **k: None
    recovery.clear = lambda: None
    backup = BackupService()
    backup.create_backup = lambda: None

    clock = FixedClock(date(2026, 4, 1))
    ApproveReport(uow_factory, recovery, backup, EventBus(), clock).execute(RPT)

    assert report_version(factory) == 2  # mark_approved
    assert (
        security_version(factory) == 2
    )  # the dates of the extended security, then its status: one UPDATE


# --- compare and swap -----------------------------------------------------------------


def test_a_write_naming_the_stored_version_lands_and_raises_it(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        security = uow.securities.get_by_reference_id(REF)
        security.amount = Money(20000)
        security.updated_at = datetime(2026, 3, 2)
        uow.securities.update(security, expected_version=1)
        uow.commit()

    assert security_version(factory) == 2


def test_a_write_naming_an_old_version_is_refused_and_changes_nothing(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:  # someone else writes first
        uow.securities.set_inactive(REF)
        uow.commit()
    with uow_factory() as uow:
        security = uow.securities.get_by_reference_id(REF)
        security.amount = Money(77777)
        with pytest.raises(StaleVersionError) as stale:
            uow.securities.update(security, expected_version=1)

    assert stale.value.current_version == 2
    assert security_version(factory) == 2  # not 3: nothing was written
    with factory() as session:
        stored = session.execute(
            select(SecurityModel.amount).where(SecurityModel.reference_id == REF)
        ).scalar_one()
    assert stored == 10000


def test_a_replace_naming_an_old_version_is_refused(factory, uow_factory):
    _seed_security(uow_factory)
    with uow_factory() as uow:
        security = uow.securities.get_by_reference_id(REF)
        with pytest.raises(StaleVersionError) as stale:
            uow.securities.replace(REF, security, expected_version=5)

    assert stale.value.current_version == 1


def test_a_record_write_naming_an_old_version_is_refused(factory, uow_factory):
    _seed_report(uow_factory)
    with uow_factory() as uow:
        record_id = uow.reports.get_by_report_id(RPT).records[0].id
        uow.reports.update_record(record_id, {"extension_period": 6})
        uow.commit()
    with uow_factory() as uow, pytest.raises(StaleVersionError) as stale:
        uow.reports.update_record(record_id, {"extension_period": 9}, expected_version=1)

    assert stale.value.current_version == 2
    assert record_versions(factory) == [2]


def test_a_write_that_loses_a_race_after_the_check_is_refused_with_the_new_version(
    factory, uow_factory
):
    """The check passes on what this session read, and another writer commits before our
    UPDATE. The UPDATE itself is guarded (`WHERE row_version = <read>`), so it matches no row."""
    _seed_security(uow_factory)
    session = factory()
    model = session.execute(
        select(SecurityModel).where(SecurityModel.reference_id == REF)
    ).scalar_one()
    assert model.row_version == 1
    with uow_factory() as other:  # the rival commits version 2 after our read
        other.securities.set_inactive(REF)
        other.commit()

    with pytest.raises(StaleVersionError) as stale:
        compare_and_swap(session, model, 1, lambda: setattr(model, "amount", 55555))

    assert stale.value.current_version == 2
    assert security_version(factory) == 2
    session.close()


def test_a_write_that_loses_a_race_to_a_delete_reports_version_zero(factory, uow_factory):
    _seed_security(uow_factory)
    session = factory()
    model = session.execute(
        select(SecurityModel).where(SecurityModel.reference_id == REF)
    ).scalar_one()
    with uow_factory() as other:
        other.securities.delete(REF)
        other.commit()

    with pytest.raises(StaleVersionError) as stale:
        compare_and_swap(session, model, 1, lambda: setattr(model, "amount", 55555))

    assert stale.value.current_version == 0  # no stored version is ever 0: the row is gone
    session.close()


def test_an_unversioned_update_that_loses_a_race_is_the_old_not_found_error(factory, uow_factory):
    """No version named: the desktop's old behaviour, a 'changed or removed' error, not a 500."""
    _seed_security(uow_factory)
    with uow_factory() as mine:
        security = mine.securities.get_by_reference_id(REF)
        security.amount = Money(55555)
        security.updated_at = datetime(2026, 3, 2)
        # Keep the loaded row alive (the identity map holds it weakly), so this session still
        # believes in version 1 when the rival commits version 2.
        held = mine.session.execute(
            select(SecurityModel).where(SecurityModel.reference_id == REF)
        ).scalar_one()
        assert held.row_version == 1
        with uow_factory() as rival:
            rival.securities.set_inactive(REF)
            rival.commit()
        with pytest.raises(SecurityNotFoundError):
            mine.securities.update(security)
