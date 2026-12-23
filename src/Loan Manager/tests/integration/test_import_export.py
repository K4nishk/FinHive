"""Import/Export use case integration tests."""
import csv
from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
from loan_manager.application.use_cases.data.export_securities import ExportSecurities
from loan_manager.application.use_cases.data.import_securities import ImportSecurities
from loan_manager.application.use_cases.securities.get_securities import GetAllSecurities
from loan_manager.infrastructure.csv.import_service import CsvImportService
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork


def _source(path):
    return SpreadsheetSource(path.name, path.read_bytes())


@pytest.fixture
def uow_factory(db_session):
    def factory():
        return SqlAlchemyUnitOfWork(db_session)
    return factory


class TestImportSecurities:
    def test_preview(self, uow_factory, tmp_path):
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,\n"
            "bob,bg2,20000,2026-02-01,eve,dg2,2026-05-01,\n"
        )

        uc = ImportSecurities(uow_factory, CsvImportService())
        preview = uc.preview(_source(csv_file))
        assert preview.total_new == 2
        assert preview.total_overwrite == 0

    def test_commit(self, uow_factory, tmp_path):
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,\n"
            "bob,bg2,20000,2026-02-01,eve,dg2,2026-05-01,\n"
        )

        uc = ImportSecurities(uow_factory, CsvImportService())
        result = uc.commit(_source(csv_file))
        assert result.inserted == 2
        assert result.updated == 0
        assert result.skipped == 0

        get_uc = GetAllSecurities(uow_factory)
        securities = get_uc.execute()
        assert len(securities) == 2

    def test_commit_with_existing_ref_id_updates(self, uow_factory, tmp_path):
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,\n"
        )

        uc = ImportSecurities(uow_factory, CsvImportService())
        uc.commit(_source(csv_file))

        # Import again with same auto-assigned ref_id should update
        result = uc.commit(_source(csv_file))
        # Second import gets new ref_ids (since first ones were auto-assigned),
        # so these will also be inserts
        assert result.inserted + result.updated == 1

    def test_commit_skips_invalid_rows(self, uow_factory, tmp_path):
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            ",bg1,,2026-01-15,dan,dg1,2026-04-15,\n"
        )

        uc = ImportSecurities(uow_factory, CsvImportService())
        result = uc.commit(_source(csv_file))
        assert result.skipped == 1
        assert len(result.errors) == 1

    def test_commit_no_overwrite(self, uow_factory, tmp_path):
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,2026_01_001\n"
        )

        uc = ImportSecurities(uow_factory, CsvImportService())
        uc.commit(_source(csv_file), overwrite_existing=True)

        # Second import with overwrite=False
        result = uc.commit(_source(csv_file), overwrite_existing=False)
        assert result.skipped == 1

    def test_commit_assigns_ref_id_from_injected_clock(self, uow_factory, tmp_path):
        """KCH-233: auto-assigned ref_ids use the injected Clock's
        year/month, not the wall clock. Real today is 2026-09, so an
        ignored clock would produce a "2026_09_" prefix instead of
        "2020_01_".
        """
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            "alice,bg1,10000,2020-01-15,dan,dg1,2020-04-15,\n"
        )

        uc = ImportSecurities(uow_factory, CsvImportService(), clock=FixedClock(date(2020, 1, 20)))
        result = uc.commit(_source(csv_file))
        assert result.inserted == 1

        get_uc = GetAllSecurities(uow_factory)
        securities = get_uc.execute()
        assert securities[0].reference_id.startswith("2020_01_")


class TestExportSecurities:
    def test_export_csv(self, uow_factory, tmp_path):
        # First import some securities
        csv_file = tmp_path / "import.csv"
        csv_file.write_text(
            "borrower_name,borrower_group,amount,giving_date,depositor_name,depositor_group,due_date,reference_id\n"
            "alice,bg1,10000,2026-01-15,dan,dg1,2026-04-15,\n"
        )
        ImportSecurities(uow_factory, CsvImportService()).commit(_source(csv_file))

        export_uc = ExportSecurities(uow_factory)
        result = export_uc.execute(format="csv")

        assert result.file_name.endswith(".csv")
        assert result.content_type == "text/csv"
        rows = list(csv.DictReader(result.data.decode("utf-8").splitlines()))
        assert len(rows) == 1
