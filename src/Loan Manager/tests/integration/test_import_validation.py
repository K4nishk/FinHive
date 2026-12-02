"""ImportLoans: preview tells the truth, commit never guesses or overwrites.

Regression tests for the "every line item errors" report (2026-11-18) and the
two silent failures found while reproducing it: an unreadable date imported as
today, and an auto-assigned reference_id overwriting an existing loan.
"""
from __future__ import annotations

from datetime import date, datetime

import pytest
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
from loan_manager.application.use_cases.data.import_loans import ImportLoans
from loan_manager.application.use_cases.loans.get_loans import GetAllLoans
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import LoanStatus
from loan_manager.infrastructure.csv.import_service import CsvImportService
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork

TODAY = date(2026, 1, 20)


@pytest.fixture
def uow_factory(db_session):
    def factory():
        return SqlAlchemyUnitOfWork(db_session)
    return factory


@pytest.fixture
def importer(uow_factory):
    return ImportLoans(uow_factory, CsvImportService(), clock=FixedClock(TODAY))


def _csv(tmp_path, text):
    path = tmp_path / "import.csv"
    path.write_text(text, encoding="utf-8")
    return SpreadsheetSource(path.name, path.read_bytes())


def _loans(uow_factory):
    return {loan.reference_id: loan for loan in GetAllLoans(uow_factory).execute()}


def test_preview_counts_problem_rows_and_says_why(importer, tmp_path):
    path = _csv(
        tmp_path,
        "borrower_name,amount,giving_date\n"
        "alice,100,2026-01-15\n"
        ",200,2026-01-15\n"
        "carol,12.5,2026-01-15\n",
    )
    preview = importer.preview(path)
    assert preview.file_error is None
    assert preview.total_new == 1
    assert preview.total_invalid == 2
    assert any(p.startswith("Line 3:") and "borrower_name" in p for p in preview.problems)
    assert any(p.startswith("Line 4:") and "amount" in p for p in preview.problems)


def test_headerless_file_previews_as_a_file_error_and_commits_nothing(
    importer, uow_factory, tmp_path
):
    path = _csv(tmp_path, "smith jeff,1000,deadpool,2026-03-07,2026-04-06,D,B\n")
    preview = importer.preview(path)
    assert preview.file_error is not None
    assert preview.total_new == 0

    result = importer.commit(path)
    assert result.inserted == 0
    assert result.errors and "column names" in result.errors[0]
    assert _loans(uow_factory) == {}


def test_unreadable_date_row_is_skipped_not_imported_as_today(importer, uow_factory, tmp_path):
    path = _csv(
        tmp_path,
        "borrower_name,amount,giving_date,due_date\n"
        "alice,100,2026-01-15,2026-04-15\n"
        "bob,200,31-31-2026,2026-04-15\n",
    )
    result = importer.commit(path)
    assert result.inserted == 1
    assert result.skipped == 1
    assert any("giving_date" in e for e in result.errors)
    assert [loan.borrower_name for loan in _loans(uow_factory).values()] == ["alice"]


def test_friendly_spreadsheet_imports_every_row(importer, uow_factory, tmp_path):
    path = _csv(
        tmp_path,
        "Borrower Name,Borrower Group,Amount,Giving Date,Depositor Name,Depositor Group,Due Date\n"
        'Ravi,Family,"1,00,000",15/01/2026,Mohan,Personal,15/04/2026\n'
        'Asha,Business,"₹ 50,000",20/01/2026,Mohan,Personal,20/04/2026\n',
    )
    result = importer.commit(path)
    assert (result.inserted, result.skipped, result.errors) == (2, 0, [])
    amounts = sorted(loan.amount for loan in _loans(uow_factory).values())
    assert amounts == [50000, 100000]


def test_auto_assigned_reference_id_never_overwrites_an_existing_loan(
    importer, uow_factory, tmp_path
):
    # A loan holding 2026_01_001 while the month counter was never bumped --
    # what an earlier import with explicit reference_ids left behind.
    now = datetime(2026, 1, 10, 9, 0)
    with uow_factory() as uow:
        uow.loans.save(
            Loan(
                id=None, reference_id=ReferenceId("2026_01_001"), borrower_name="existing",
                borrower_group="", depositor_name="dep", depositor_group=None,
                amount=Money(999), giving_date=date(2026, 1, 10), due_period=None,
                due_date=date(2026, 4, 10), status=LoanStatus.ACTIVE, is_active=True,
                created_at=now, updated_at=now,
            )
        )
        uow.commit()

    result = importer.commit(_csv(tmp_path, "borrower_name,amount\nnewcomer,100\n"))

    assert (result.inserted, result.updated) == (1, 0)
    loans = _loans(uow_factory)
    assert loans["2026_01_001"].borrower_name == "existing"
    assert loans["2026_01_002"].borrower_name == "newcomer"


def test_explicit_reference_id_advances_the_month_counter(importer, uow_factory, tmp_path):
    importer.commit(_csv(tmp_path, "borrower_name,amount,reference_id\nalice,100,2026_01_005\n"))
    importer.commit(_csv(tmp_path, "borrower_name,amount\nbob,100\n"))
    by_borrower = {loan.borrower_name: ref for ref, loan in _loans(uow_factory).items()}
    assert by_borrower == {"alice": "2026_01_005", "bob": "2026_01_006"}


def test_legacy_reference_id_is_replaced_and_the_preview_says_so(importer, uow_factory, tmp_path):
    path = _csv(tmp_path, "borrower_name,amount,reference_id\nalice,100,LN-0042\n")
    preview = importer.preview(path)
    assert preview.total_new == 1 and preview.total_invalid == 0
    assert any("LN-0042" in n for n in preview.notes)

    result = importer.commit(path)
    assert result.inserted == 1
    assert list(_loans(uow_factory)) == ["2026_01_001"]


def test_reference_id_repeated_in_the_file_is_a_problem_on_the_later_line(
    importer, uow_factory, tmp_path
):
    path = _csv(
        tmp_path,
        "borrower_name,amount,reference_id\n"
        "alice,100,2026_01_001\n"
        "bob,200,2026_01_001\n",
    )
    preview = importer.preview(path)
    assert preview.total_new == 1 and preview.total_invalid == 1
    assert any(p.startswith("Line 3:") and "line 2" in p for p in preview.problems)

    importer.commit(path)
    assert _loans(uow_factory)["2026_01_001"].borrower_name == "alice"


def test_failed_save_rolls_back_and_flags_the_result(importer, uow_factory, tmp_path, monkeypatch):
    from loan_manager.infrastructure.repositories.sqlalchemy_loan_repo import (
        SqlAlchemyLoanRepository,
    )

    def boom(self, loan):
        raise RuntimeError("disk full")

    monkeypatch.setattr(SqlAlchemyLoanRepository, "save", boom)
    result = importer.commit(_csv(tmp_path, "borrower_name,amount\nalice,100\n"))

    assert result.rolled_back is True
    assert (result.inserted, result.updated) == (0, 0)
    assert result.errors and "Nothing was imported" in result.errors[0]
    monkeypatch.undo()
    assert _loans(uow_factory) == {}
