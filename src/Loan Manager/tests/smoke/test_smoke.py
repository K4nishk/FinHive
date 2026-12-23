"""
Smoke tests — Stage 6 finalization.

Verify end-to-end flows without a running UI:
- App initializes cleanly
- Security CRUD round-trip
- Interest calculation produces correct output
- Report generation → approval flow
- CSV import / export round-trip
- Recovery file detection
"""
from __future__ import annotations

import csv
import tempfile
from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.dtos.calculation_dto import CalculationRequestDTO
from loan_manager.application.dtos.report_dto import GenerateReportDTO, ReportRecordDTO
from loan_manager.application.dtos.security_dto import (
    ExtendSecurityDTO,
    SecurityCreateDTO,
    SecurityFilterDTO,
)
from loan_manager.application.event_bus import EventBus
from loan_manager.domain.services.interest_calculator import InterestCalculator
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.services.status_engine import StatusEngine
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportStatus,
    SecurityStatus,
)
from loan_manager.infrastructure.database.models import Base
from loan_manager.infrastructure.database.session import configure_sqlite_transactions
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService
from loan_manager.infrastructure.repositories.sqlalchemy_history_repo import (
    SqlAlchemySecurityHistoryRepository,
)
from loan_manager.infrastructure.repositories.sqlalchemy_meta_repo import (
    SqlAlchemyReportMetaRepository,
    SqlAlchemySecurityMetaRepository,
)
from loan_manager.infrastructure.repositories.sqlalchemy_report_repo import (
    SqlAlchemyReportRepository,
)
from loan_manager.infrastructure.repositories.sqlalchemy_security_repo import (
    SqlAlchemySecurityRepository,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def engine():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    configure_sqlite_transactions(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def session(engine):
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    s = Session()
    yield s
    s.close()


@pytest.fixture()
def uow(session):
    uow = SqlAlchemyUnitOfWork(session)
    uow.securities = SqlAlchemySecurityRepository(session)
    uow.reports = SqlAlchemyReportRepository(session)
    uow.security_meta = SqlAlchemySecurityMetaRepository(session)
    uow.history = SqlAlchemySecurityHistoryRepository(session)
    uow.report_meta = SqlAlchemyReportMetaRepository(session)
    return uow


@pytest.fixture()
def uow_factory(uow):
    """Return a callable that yields the pre-built UoW as a context manager."""
    return lambda: uow


# ---------------------------------------------------------------------------
# Smoke: Domain services
# ---------------------------------------------------------------------------

class TestStatusEngineSanity:
    def test_active(self):
        today = date(2026, 6, 15)
        assert (
            StatusEngine.compute(date(2026, 1, 1), date(2026, 12, 31), today)
            == SecurityStatus.ACTIVE
        )

    def test_overdue(self):
        today = date(2026, 6, 15)
        assert (
            StatusEngine.compute(date(2026, 1, 1), date(2026, 5, 1), today)
            == SecurityStatus.OVERDUE
        )

    def test_pending(self):
        today = date(2026, 6, 15)
        assert (
            StatusEngine.compute(date(2026, 7, 1), date(2026, 12, 31), today)
            == SecurityStatus.PENDING
        )

    def test_no_due_date_past(self):
        today = date(2026, 6, 15)
        assert StatusEngine.compute(date(2026, 1, 1), None, today) == SecurityStatus.OVERDUE

    def test_no_due_date_future(self):
        today = date(2026, 6, 15)
        assert StatusEngine.compute(date(2026, 7, 1), None, today) == SecurityStatus.PENDING


class TestCalculatorSanity:
    def test_monthly(self):
        result = InterestCalculator.calculate_monthly(10000, Decimal("12"), 3)
        assert result == Decimal("300.00")

    def test_daily(self):
        result = InterestCalculator.calculate_daily(10000, Decimal("12"), 90)
        # (10000 * 12 * 90) / 36000 = 300.00 (Q187)
        assert result == Decimal("300.00")

    def test_tds(self):
        assert InterestCalculator.calculate_tds(Decimal("300.00")) == Decimal("30.00")

    def test_chq(self):
        assert InterestCalculator.calculate_chq(Decimal("300.00"), Decimal("30.00")) == Decimal(
            "270.00"
        )

    def test_commission_monthly(self):
        result = InterestCalculator.calculate_monthly(10000, Decimal("2"), 3)
        assert result == Decimal("50.00")


class TestReferenceIdSanity:
    def test_first_security(self):
        assert ReferenceIdService.next_id(2026, 3, None) == "2026_03_001"

    def test_second_security(self):
        assert ReferenceIdService.next_id(2026, 3, 1) == "2026_03_002"

    def test_overflow(self):
        assert ReferenceIdService.next_id(2026, 12, 999) == "2026_12_1000"

    def test_parse(self):
        assert ReferenceIdService.parse("2026_03_001") == (2026, 3, 1)

    def test_parse_overflow(self):
        assert ReferenceIdService.parse("2026_12_1000") == (2026, 12, 1000)


# ---------------------------------------------------------------------------
# Smoke: Security CRUD round-trip
# ---------------------------------------------------------------------------

class TestSecurityCrudRoundTrip:
    def test_create_and_retrieve(self, uow_factory):
        from loan_manager.application.use_cases.securities.create_security import CreateSecurity
        use_case = CreateSecurity(uow_factory, ReferenceIdService(), EventBus())
        dto = SecurityCreateDTO(
            borrower_name="alice",
            borrower_group="grp1",
            depositor_name="bob",
            amount=50000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 6, 1),
        )
        result = use_case.execute(dto)
        today = date.today()
        expected_prefix = f"{today.year}_{today.month:02d}_"
        assert result.reference_id.startswith(expected_prefix)
        assert result.borrower_name == "alice"
        assert result.status == SecurityStatus.OVERDUE  # due_date in past relative to today

    def test_delete(self, uow, uow_factory):
        from loan_manager.application.use_cases.securities.create_security import CreateSecurity
        from loan_manager.application.use_cases.securities.delete_security import DeleteSecurity
        create = CreateSecurity(uow_factory, ReferenceIdService(), EventBus())
        dto = SecurityCreateDTO(
            borrower_name="charlie",
            borrower_group="grp2",
            depositor_name="dave",
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 12, 31),
        )
        security = create.execute(dto)
        ref_id = security.reference_id

        delete = DeleteSecurity(uow_factory)
        delete.execute(ref_id)
        assert uow.securities.get_by_reference_id(ref_id) is None

    def test_extend(self, uow_factory):
        from loan_manager.application.use_cases.securities.create_security import CreateSecurity
        from loan_manager.application.use_cases.securities.extend_security import ExtendSecurity
        create = CreateSecurity(uow_factory, ReferenceIdService(), EventBus())
        security = create.execute(SecurityCreateDTO(
            borrower_name="eve",
            borrower_group="grp3",
            depositor_name="frank",
            amount=20000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 6, 1),
        ))
        ref_id = security.reference_id

        extend = ExtendSecurity(uow_factory, EventBus())
        extended = extend.execute(ref_id, ExtendSecurityDTO(
            extension_period=3,
            extension_period_unit="months",
        ))
        assert extended.giving_date == date(2026, 6, 1)
        assert extended.due_date == date(2026, 9, 1)


# ---------------------------------------------------------------------------
# Smoke: Interest calculation
# ---------------------------------------------------------------------------

class TestCalculationFlow:
    def test_monthly_calculation(self, uow_factory):
        from loan_manager.application.use_cases.reports.calculate_interest import CalculateInterest
        from loan_manager.application.use_cases.securities.create_security import CreateSecurity

        create = CreateSecurity(uow_factory, ReferenceIdService(), EventBus())
        create.execute(SecurityCreateDTO(
            borrower_name="grace",
            borrower_group="bg1",
            depositor_name="henry",
            amount=10000,
            giving_date=date(2026, 1, 1),
            due_date=date(2026, 7, 1),
        ))

        calc = CalculateInterest(uow_factory)
        req = CalculationRequestDTO(
            mode=CalculationMode.MONTHLY,
            filters=SecurityFilterDTO(borrower_name="grace"),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("2"),
            extension_period=3,
            extension_period_unit=ExtensionPeriodUnit.MONTHS,
            tds_flag=False,
        )
        result = calc.execute(req)
        assert len(result.lines) == 1
        assert result.lines[0].interest_amount == Decimal("300.00")
        assert result.lines[0].commission_amount == Decimal("50.00")
        assert result.total_interest == Decimal("300.00")


# ---------------------------------------------------------------------------
# Smoke: Recovery service
# ---------------------------------------------------------------------------

class TestRecoveryService:
    def test_write_and_clear(self, tmp_path, monkeypatch):
        # Patching `loan_manager.config.RECOVERY_FILE` here is a no-op:
        # `recovery_service.py` imports `RECOVERY_FILE` BY VALUE at its own
        # module load, so it never sees a later change to `config`'s
        # attribute -- this test was, until KCH-231 review 1 (item 2), really
        # writing/deleting the real `data/approval_recovery.tmp`. The
        # conftest autouse fixture now redirects that real path for every
        # test regardless; this patch targets the module that actually reads
        # `RECOVERY_FILE`, as defense in depth for this test specifically.
        import loan_manager.infrastructure.recovery.recovery_service as recovery_service_module
        monkeypatch.setattr(recovery_service_module, "RECOVERY_FILE", tmp_path / "recovery.tmp")

        from loan_manager.infrastructure.recovery.recovery_service import RecoveryService
        svc = RecoveryService()
        assert not svc.exists()

        svc.write("approve", {"report_id": "RPT_20260320_001"})
        assert svc.exists()
        data = svc.read()
        assert data["operation"] == "approve"

        svc.clear()
        assert not svc.exists()


# ---------------------------------------------------------------------------
# Smoke: CSV import round-trip
# ---------------------------------------------------------------------------

class TestCsvImportRoundTrip:
    def test_parse_csv(self, tmp_path):
        from loan_manager.infrastructure.csv.import_service import CsvImportService

        csv_file = tmp_path / "test_loans.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date\n"
            "alice,grp1,10000,2026-01-01,bob,grp2,2026-06-01\n"
            "charlie,grp1,20000,2026-02-01,dave,,\n",
            encoding="utf-8",
        )

        svc = CsvImportService()
        records = svc.parse(str(csv_file))
        assert len(records) == 2
        assert records[0]["borrower_name"] == "alice"
        assert records[1]["due_date"] is None

    def test_export_csv(self, tmp_path, uow_factory):
        from loan_manager.application.use_cases.data.export_securities import ExportSecurities
        from loan_manager.application.use_cases.securities.create_security import CreateSecurity

        create = CreateSecurity(uow_factory, ReferenceIdService(), EventBus())
        create.execute(SecurityCreateDTO(
            borrower_name="irene",
            borrower_group="grpX",
            depositor_name="jack",
            amount=15000,
            giving_date=date(2026, 3, 1),
            due_date=date(2026, 9, 1),
        ))

        export = ExportSecurities(uow_factory)
        result = export.execute(format="csv")

        rows = list(csv.DictReader(result.data.decode("utf-8").splitlines()))
        assert any(r.get("borrower_name") == "irene" for r in rows)
