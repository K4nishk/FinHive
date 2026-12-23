"""API seams S1, S2, S4, S5: the use cases an HTTP adapter and the desktop share.

S1 bytes in through a reader port, S2 bytes out, S4 coded messages, S5 a
reference id clash is retried. Each test names the property it guards.
"""
from __future__ import annotations

import ast
import csv
import io
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import loan_manager
import loan_manager.presentation.tabs.settings_tab as settings_tab
import pytest
from loan_manager.application.dtos.loan_dto import LoanCreateDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.spreadsheet import (
    MAX_MINT_ATTEMPTS,
    DuplicateReferenceIdError,
    ImportMessageCode,
    ParsedFile,
    SpreadsheetSource,
)
from loan_manager.application.use_cases.data.export_loans import ExportLoans
from loan_manager.application.use_cases.data.import_loans import ImportLoans
from loan_manager.application.use_cases.loans.create_loan import CreateLoan
from loan_manager.application.use_cases.loans.get_loans import GetAllLoans
from loan_manager.domain.errors import ReferenceIdUnavailableError
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.infrastructure.csv.import_service import CsvImportService
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork

TODAY = date(2026, 1, 20)
HEADER = "borrower_name,amount,giving_date,reference_id\n"


def _src(text, name="in.csv"):
    return SpreadsheetSource(name, text.encode("utf-8"))


@pytest.fixture
def uow_factory(db_session):
    return lambda: SqlAlchemyUnitOfWork(db_session)


def _dto(name="alice"):
    return LoanCreateDTO(
        borrower_name=name, borrower_group="g", depositor_name="d", amount=100,
        giving_date=date(2026, 1, 5), due_date=date(2026, 4, 5),
    )


# --- S1: bytes in through a port ------------------------------------------------


class _StubReader:
    def __init__(self):
        self.seen = []

    def read(self, source):
        self.seen.append(source)
        return ParsedFile(file_error="stub", file_error_code=ImportMessageCode.FILE_EMPTY)


def test_import_reads_through_the_injected_reader(uow_factory):
    reader = _StubReader()
    source = _src("x")
    preview = ImportLoans(uow_factory, reader).preview(source)
    assert reader.seen == [source]
    assert preview.file_error == "stub"
    assert preview.file_path == "in.csv"


def test_commit_works_from_bytes_with_no_file_on_disk(uow_factory):
    uc = ImportLoans(uow_factory, CsvImportService(), clock=FixedClock(TODAY))
    result = uc.commit(_src(HEADER + "alice,100,2026-01-15,\n", name="never-saved.csv"))
    assert result.inserted == 1


def test_import_loans_does_not_import_infrastructure():
    root = Path(loan_manager.__file__).parent / "application" / "use_cases" / "data"
    tree = ast.parse((root / "import_loans.py").read_text())
    modules = [
        n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    ]
    assert not [m for m in modules if ".infrastructure" in m]


def test_parse_by_path_still_works_for_the_migration(tmp_path):
    path = tmp_path / "old.csv"
    path.write_text(HEADER + "alice,100,2026-01-15,\n")
    rows = CsvImportService().parse(str(path))
    assert rows[0]["borrower_name"] == "alice" and rows[0]["amount"] == 100


def test_xlsx_is_read_from_bytes():
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(["borrower_name", "amount"])
    wb.active.append(["alice", 100])
    buf = io.BytesIO()
    wb.save(buf)
    parsed = CsvImportService().read(SpreadsheetSource("in.xlsx", buf.getvalue()))
    assert parsed.rows[0].values["amount"] == 100


def test_desktop_import_commits_from_the_bytes_it_read(tmp_path, monkeypatch, uow_factory):
    path = tmp_path / "pick.csv"
    path.write_text(HEADER + "alice,100,2026-01-15,\n")
    monkeypatch.setattr(
        settings_tab.QFileDialog, "getOpenFileName", lambda *a, **k: (str(path), "")
    )

    class Dialog:
        DialogCode = SimpleNamespace(Accepted=1)

        def __init__(self, preview, parent): ...
        def exec(self):
            path.unlink()  # the file is gone before commit
            return 1
        def should_proceed(self):
            return True

    criticals = []

    class Box:
        Icon = SimpleNamespace(Information=0)
        critical = staticmethod(lambda *a: criticals.append(a))

        def __init__(self, *a, **k): ...
        def exec(self): ...
        def setInformativeText(self, *_): ...
        def setDetailedText(self, *_): ...

    monkeypatch.setattr(settings_tab, "ImportPreviewDialog", Dialog)
    monkeypatch.setattr(settings_tab, "QMessageBox", Box)
    fake = SimpleNamespace(
        _container=SimpleNamespace(
            get_import_loans=lambda: ImportLoans(
                uow_factory, CsvImportService(), clock=FixedClock(TODAY))
        ),
        _main_window=None,
    )
    settings_tab.SettingsTab._on_import(fake)
    assert criticals == []
    assert len(GetAllLoans(uow_factory).execute()) == 1


# --- S2: bytes out --------------------------------------------------------------


def test_export_returns_csv_bytes_and_writes_no_file(uow_factory):
    CreateLoan(uow_factory, ReferenceIdService(), EventBus()).execute(_dto())
    out = ExportLoans(uow_factory).execute("csv")
    assert out.content_type == "text/csv"
    assert out.file_name.startswith("loans_export_") and out.file_name.endswith(".csv")
    assert out.data.decode().startswith('"reference_id",')  # every field is quoted (Q58)
    assert list(csv.DictReader(out.data.decode().splitlines()))[0]["borrower_name"] == "alice"


def test_export_xlsx_returns_a_workbook(uow_factory):
    out = ExportLoans(uow_factory).execute("xlsx")
    assert out.content_type.endswith("spreadsheetml.sheet")
    assert out.file_name.endswith(".xlsx")
    assert out.data[:2] == b"PK"


def test_desktop_export_writes_the_returned_bytes_to_the_export_dir(uow_factory, monkeypatch):
    shown = []
    monkeypatch.setattr(settings_tab.QMessageBox, "information", lambda *a: shown.append(a))
    fake = SimpleNamespace(
        _container=SimpleNamespace(get_uow=uow_factory), _main_window=None
    )
    settings_tab.SettingsTab._on_export(fake, "csv")
    files = list(settings_tab.EXPORT_DIR.glob("loans_export_*.csv"))
    assert len(files) == 1 and files[0].read_text().startswith('"reference_id",')  # every field is quoted (Q58)
    assert shown


# --- S4: coded messages ---------------------------------------------------------


def test_preview_problems_and_notes_carry_codes_lines_and_fields(uow_factory):
    uc = ImportLoans(uow_factory, CsvImportService(), clock=FixedClock(TODAY))
    preview = uc.preview(_src(
        "borrower_name,amount,giving_date,reference_id\n"
        "alice,100,,LN-1\n"
        ",200,2026-01-15,\n"
        "carol,12.5,2026-01-15,\n"
        "dan,x,nope,\n"
    ))
    got = {(i.code, i.line, i.field) for i in preview.problem_items}
    assert (ImportMessageCode.REQUIRED_BLANK, 3, "borrower_name") in got
    assert (ImportMessageCode.AMOUNT_HAS_PAISE, 4, "amount") in got
    assert (ImportMessageCode.AMOUNT_NOT_NUMBER, 5, "amount") in got
    assert (ImportMessageCode.DATE_UNREADABLE, 5, "giving_date") in got
    notes = {i.code for i in preview.note_items}
    assert {ImportMessageCode.GIVING_DATE_BLANK, ImportMessageCode.LEGACY_REFERENCE_ID} <= notes
    # the desktop strings are unchanged
    assert any(p.startswith("Line 4:") and "paise" in p for p in preview.problems)
    assert all(i.message.startswith(f"Line {i.line}: ") for i in preview.problem_items)


@pytest.mark.parametrize("text, code", [
    ("", ImportMessageCode.FILE_EMPTY),
    ("amount\n100\n", ImportMessageCode.HEADER_MISSING_REQUIRED),
    ("smith,1000\n", ImportMessageCode.HEADER_LOOKS_LIKE_DATA),
    ("foo,bar\n1,2\n", ImportMessageCode.HEADER_UNRECOGNISED),
    ("name,borrower,amount\na,b,1\n", ImportMessageCode.HEADER_DUPLICATE),
    ("borrower_name,amount,giving_date\na,1,31/01/2026\nb,1,01/31/2026\n",
     ImportMessageCode.DATES_MIXED_ORDER),
])
def test_each_file_level_failure_has_its_code_on_preview_and_commit(uow_factory, text, code):
    uc = ImportLoans(uow_factory, CsvImportService(), clock=FixedClock(TODAY))
    preview = uc.preview(_src(text))
    assert [i.code for i in preview.error_items] == [code]
    assert preview.error_items[0].message == preview.file_error
    result = uc.commit(_src(text))
    assert [i.code for i in result.error_items] == [code]


def test_file_encoding_and_warning_codes():
    parsed = CsvImportService().read(SpreadsheetSource("a.csv", b"\x81\x8d\x8f\x90\x9d"))
    assert parsed.file_error_code is ImportMessageCode.FILE_ENCODING
    month = CsvImportService().read(_src(
        "borrower_name,amount,giving_date\na,1,01/31/2026\n"))
    assert [w.code for w in month.warning_items] == [ImportMessageCode.DATES_READ_MONTH_FIRST]
    amb = CsvImportService().read(_src(
        "borrower_name,amount,giving_date\na,1,04/05/2026\n"))
    assert [w.code for w in amb.warning_items] == [ImportMessageCode.DATES_AMBIGUOUS_DAY_FIRST]


def test_row_level_codes_for_extra_cells_negative_amount_and_repeated_id(uow_factory):
    uc = ImportLoans(uow_factory, CsvImportService(), clock=FixedClock(TODAY))
    result = uc.commit(_src(
        "borrower_name,amount,reference_id\n"
        "a,100,2026_01_007,extra\n"
        "b,-5,\n"
        "c,100,2026_01_008\n"
        "d,100,2026_01_008\n"
        "e,,\n"
    ))
    codes = {(i.code, i.line) for i in result.error_items}
    assert (ImportMessageCode.ROW_EXTRA_CELLS, 2) in codes
    assert (ImportMessageCode.AMOUNT_NEGATIVE, 3) in codes
    assert (ImportMessageCode.REFERENCE_ID_REPEATED, 5) in codes
    assert (ImportMessageCode.REQUIRED_BLANK, 6) in codes
    assert len(result.error_items) >= len(result.errors)


# --- S5: a reference id clash is retried ----------------------------------------


class _BlindOnce:
    """Wraps a unit of work so the other writer's row is invisible to the
    first lookup of `ref`, as if it had not committed yet when the id was
    minted. The INSERT then meets the real unique index."""

    def __init__(self, uow, ref):
        self._uow, self._ref, self._used = uow, ref, False
        self.loan_meta = uow.loan_meta
        self.loans = uow.loans
        real_get = uow.loans.get_by_reference_id

        def blind_get(ref_id):
            if ref_id == self._ref and not self._used:
                self._used = True
                return None
            return real_get(ref_id)

        uow.loans.get_by_reference_id = blind_get

    def __getattr__(self, name):
        return getattr(self._uow, name)


def _seed(uow_factory, ref="2026_01_001"):
    ImportLoans(uow_factory, CsvImportService(), clock=FixedClock(TODAY)).commit(
        _src(f"borrower_name,amount,reference_id\nseed,100,{ref}\n")
    )


def test_repository_add_raises_duplicate_error_on_a_lost_insert_race(uow_factory):
    _seed(uow_factory)
    uow = uow_factory()
    clash = uow.loans.get_by_reference_id("2026_01_001")
    clash.id = None
    clash.borrower_name = "newcomer"
    with pytest.raises(DuplicateReferenceIdError) as err:
        uow.loans.add(clash)
    assert err.value.reference_id == "2026_01_001"
    assert "newcomer" not in str(err.value)
    assert uow.loans.get_by_reference_id("2026_01_001").borrower_name == "seed"


def test_a_real_clash_is_retried_and_earlier_staged_loans_survive(uow_factory):
    _seed(uow_factory, ref="2026_01_003")
    create = CreateLoan(uow_factory, ReferenceIdService(), EventBus(), FixedClock(TODAY))
    with uow_factory() as raw:
        raw.loan_meta.set_last_order("2026_01", 0)
        keep = create.stage(raw, _dto("keep"))
        assert str(keep.reference_id) == "2026_01_001"
        raw.loan_meta.set_last_order("2026_01", 2)
        blind = _BlindOnce(raw, "2026_01_003")
        late = create.stage(blind, _dto("late"))
        assert str(late.reference_id) == "2026_01_004"
        raw.commit()
    names = {str(x.reference_id): x.borrower_name for x in GetAllLoans(uow_factory).execute()}
    assert names == {
        "2026_01_001": "keep", "2026_01_003": "seed", "2026_01_004": "late",
    }


def _clashing_uow(clashes, seen):
    """A unit of work whose `add` loses the race `clashes` times, then works.

    A fake on purpose. On a real SQLite ledger a second real clash cannot
    happen: the loser keeps the write lock after its first failed INSERT until
    it commits, so no rival can slip in again. Do not turn this into a
    real-connection test; it would only ever pass or flake.
    """

    class Flaky(SqlAlchemyUnitOfWork):
        def __init__(self, session):
            super().__init__(session)
            real = self.loans.add

            def add(loan):
                seen.append(str(loan.reference_id))
                if len(seen) <= clashes:
                    raise DuplicateReferenceIdError(str(loan.reference_id))
                return real(loan)

            self.loans.add = add

    return Flaky


def test_create_loan_retries_with_the_next_id_after_duplicate(uow_factory):
    _seed(uow_factory)  # 2026_01_001 exists, counter is at 1
    seen = []
    session = uow_factory().session
    flaky = _clashing_uow(1, seen)
    create = CreateLoan(lambda: flaky(session), ReferenceIdService(), EventBus(), FixedClock(TODAY))
    out = create.execute(_dto("bob"))
    assert seen == ["2026_01_002", "2026_01_003"]
    assert out.reference_id == "2026_01_003"


def test_create_loan_succeeds_after_two_clashes(uow_factory):
    _seed(uow_factory)
    seen = []
    session = uow_factory().session
    flaky = _clashing_uow(2, seen)
    create = CreateLoan(lambda: flaky(session), ReferenceIdService(), EventBus(), FixedClock(TODAY))
    out = create.execute(_dto("bob"))
    assert seen == ["2026_01_002", "2026_01_003", "2026_01_004"]
    assert out.reference_id == "2026_01_004"
    stored = {str(x.reference_id): x.borrower_name for x in GetAllLoans(uow_factory).execute()}
    assert stored == {"2026_01_001": "seed", "2026_01_004": "bob"}


def test_create_loan_gives_up_after_max_attempts_with_a_domain_error(uow_factory):
    seen = []
    session = uow_factory().session
    always = _clashing_uow(99, seen)
    create = CreateLoan(
        lambda: always(session), ReferenceIdService(), EventBus(), FixedClock(TODAY)
    )
    with pytest.raises(ReferenceIdUnavailableError) as err:
        create.execute(_dto("secret-name"))
    assert MAX_MINT_ATTEMPTS == 3
    assert len(seen) == 3
    assert err.value.attempts == 3
    assert "secret-name" not in str(err.value) and "2026_01" not in str(err.value)
    assert GetAllLoans(uow_factory).execute() == []


def test_import_retries_a_minted_id_that_clashes(uow_factory):
    seen = []

    class Flaky(SqlAlchemyUnitOfWork):
        def __init__(self, session):
            super().__init__(session)
            real = self.loans.add

            def add(loan):
                seen.append(str(loan.reference_id))
                if len(seen) == 1:
                    raise DuplicateReferenceIdError(str(loan.reference_id))
                return real(loan)

            self.loans.add = add

    session = uow_factory().session
    uc = ImportLoans(lambda: Flaky(session), CsvImportService(), clock=FixedClock(TODAY))
    result = uc.commit(_src("borrower_name,amount\nalice,100\n"))
    assert result.inserted == 1 and result.errors == []
    assert seen == ["2026_01_001", "2026_01_002"]


def test_import_reports_and_undoes_everything_when_retries_run_out(uow_factory):
    class Always(SqlAlchemyUnitOfWork):
        def __init__(self, session):
            super().__init__(session)

            def add(loan):
                raise DuplicateReferenceIdError(str(loan.reference_id))

            self.loans.add = add

    session = uow_factory().session
    uc = ImportLoans(lambda: Always(session), CsvImportService(), clock=FixedClock(TODAY))
    result = uc.commit(_src("borrower_name,amount\nalice,100\n"))
    assert result.inserted == 0
    assert "DuplicateReferenceIdError" in result.errors[0]
    assert result.error_items[0].code is ImportMessageCode.ROW_SAVE_FAILED
