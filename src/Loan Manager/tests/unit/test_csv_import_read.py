"""CsvImportService.read(): what a real spreadsheet export looks like.

Every case here is a file a user can produce from Excel or a bank download
and that the old parser either rejected row by row ("missing required
fields") or, worse, accepted with a wrong value. Each test names the property
it guards; see-it-fail-first evidence is in the PR body.
"""
from __future__ import annotations

from datetime import date, datetime

from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
from loan_manager.infrastructure.csv.import_service import CsvImportService

HEADER = (
    "borrower_name,borrower_group,amount,giving_date,"
    "depositor_name,depositor_group,due_date,reference_id\n"
)


def _read(tmp_path, text, name="in.csv", encoding="utf-8"):
    return CsvImportService().read(SpreadsheetSource(name, text.encode(encoding)))


# --- file-level problems ------------------------------------------------------


def test_headerless_file_is_a_file_error_that_shows_the_expected_header(tmp_path):
    # The shape of ~/Downloads/sampleInput.csv: data on line 1, no column names.
    parsed = _read(
        tmp_path,
        "smith jeff,1000,deadpool,2026-03-07,2026-04-06,D,B\n"
        "peter quill,1000,erik,2026-03-07,2026-04-06,D,B\n",
    )
    assert parsed.file_error is not None
    assert "column names" in parsed.file_error
    assert "borrower_name" in parsed.file_error  # tells the user what to add
    assert parsed.rows == []


def test_missing_required_column_is_a_file_error_naming_it(tmp_path):
    parsed = _read(tmp_path, "borrower_name,giving_date\nalice,2026-01-15\n")
    assert parsed.file_error is not None
    assert "amount" in parsed.file_error


def test_two_columns_for_one_field_is_a_file_error(tmp_path):
    parsed = _read(tmp_path, "borrower_name,amount,principal\nalice,100,200\n")
    assert parsed.file_error is not None
    assert "amount" in parsed.file_error


def test_mixed_day_first_and_month_first_dates_is_a_file_error(tmp_path):
    parsed = _read(
        tmp_path,
        "borrower_name,amount,giving_date\n"
        "a,100,31/01/2026\n"   # only valid day-first
        "b,100,01/31/2026\n",  # only valid month-first
    )
    assert parsed.file_error is not None
    assert "day" in parsed.file_error and "month" in parsed.file_error


# --- headers ------------------------------------------------------------------


def test_friendly_headers_map_to_fields_and_unknown_columns_are_listed(tmp_path):
    parsed = _read(
        tmp_path,
        "Borrower Name,Borrower Group,Amount (INR),Giving Date,Depositor,"
        "Depositor Group,Due Date,Ref ID,Currency\n"
        "Ravi,Family,5000,2026-01-15,Mohan,Personal,2026-04-15,,INR\n",
    )
    assert parsed.file_error is None
    assert parsed.column_map["Borrower Name"] == "borrower_name"
    assert parsed.column_map["Amount (INR)"] == "amount"
    assert parsed.column_map["Depositor"] == "depositor_name"
    assert parsed.column_map["Ref ID"] == "reference_id"
    assert parsed.ignored_columns == ["Currency"]
    row = parsed.rows[0]
    assert row.errors == ()
    assert row.values["borrower_name"] == "ravi"
    assert row.values["amount"] == 5000
    assert row.values["due_date"] == date(2026, 4, 15)


# --- amounts ------------------------------------------------------------------


def test_grouped_and_currency_marked_amounts_parse_to_whole_rupees(tmp_path):
    parsed = _read(
        tmp_path,
        "borrower_name,amount\n"
        'a,"1,00,000"\n'
        'b,"₹ 2,500"\n'
        "c,Rs. 300\n"
        "d,50000.00\n"
        'e,"100,000"\n'
        "f,INR 75\n",
    )
    assert [r.values["amount"] for r in parsed.rows] == [100000, 2500, 300, 50000, 100000, 75]
    assert all(r.errors == () for r in parsed.rows)


def test_amount_with_paise_is_a_row_error_not_truncated(tmp_path):
    parsed = _read(tmp_path, "borrower_name,amount\na,100.50\n")
    row = parsed.rows[0]
    assert row.values["amount"] is None
    assert any("amount" in e and "whole rupees" in e for e in row.errors)


def test_negative_or_text_amount_is_a_row_error(tmp_path):
    parsed = _read(tmp_path, "borrower_name,amount\na,-500\nb,lots\n")
    assert all(r.values["amount"] is None for r in parsed.rows)
    assert all(any("amount" in e for e in r.errors) for r in parsed.rows)


def test_unquoted_comma_in_a_value_is_flagged_with_the_fix(tmp_path):
    # 1,00,000 typed without quotes splits into three cells.
    parsed = _read(tmp_path, "borrower_name,amount,depositor_name\nravi,1,00,000,mohan\n")
    row = parsed.rows[0]
    assert any("quotes" in e for e in row.errors)


# --- dates --------------------------------------------------------------------


def test_month_first_dates_are_detected_from_the_file(tmp_path):
    # Excel on an en-US Windows machine writes M/D/YYYY.
    parsed = _read(
        tmp_path,
        "borrower_name,amount,giving_date,due_date\n"
        "a,100,01/31/2026,4/20/2026\n"
        "b,100,2/3/2026,5/3/2026\n",
    )
    assert parsed.file_error is None
    assert parsed.rows[0].values["giving_date"] == date(2026, 1, 31)
    assert parsed.rows[0].values["due_date"] == date(2026, 4, 20)
    assert parsed.rows[1].values["giving_date"] == date(2026, 2, 3)  # 3 Feb, not 2 Mar


def test_ambiguous_slash_dates_read_day_first_and_say_so(tmp_path):
    parsed = _read(tmp_path, "borrower_name,amount,giving_date\na,100,04/05/2026\n")
    assert parsed.rows[0].values["giving_date"] == date(2026, 5, 4)
    assert any("day" in w for w in parsed.warnings)


def test_named_month_and_timestamp_dates_parse(tmp_path):
    parsed = _read(
        tmp_path,
        "borrower_name,amount,giving_date,due_date\n"
        'a,100,15-Jan-2026,"Mar 3, 2026"\n'
        "b,100,2026-01-15 00:00:00,15 September 2026\n",
    )
    assert parsed.rows[0].values["giving_date"] == date(2026, 1, 15)
    assert parsed.rows[0].values["due_date"] == date(2026, 3, 3)
    assert parsed.rows[1].values["giving_date"] == date(2026, 1, 15)
    assert parsed.rows[1].values["due_date"] == date(2026, 9, 15)


def test_unreadable_date_is_a_row_error_naming_the_field(tmp_path):
    parsed = _read(tmp_path, "borrower_name,amount,giving_date\na,100,not-a-date\n")
    row = parsed.rows[0]
    assert row.values["giving_date"] is None
    assert any("giving_date" in e and "not-a-date" in e for e in row.errors)


def test_blank_giving_date_is_not_an_error_but_is_noted(tmp_path):
    parsed = _read(tmp_path, "borrower_name,amount,giving_date\na,100,\n")
    row = parsed.rows[0]
    assert row.errors == ()
    assert row.values["giving_date"] is None
    assert any("giving_date" in n for n in row.notes)


# --- file shapes --------------------------------------------------------------


def test_blank_rows_are_ignored_and_line_numbers_match_the_file(tmp_path):
    blank = ",,,,,,,\n"
    parsed = _read(tmp_path, HEADER + blank + "alice,bg1,100,2026-01-15,dan,dg1,,\n" + blank)
    assert len(parsed.rows) == 1
    assert parsed.rows[0].line == 3


def test_windows_ansi_encoded_file_is_read(tmp_path):
    # Excel's plain "CSV (Comma delimited)" on Windows writes cp1252, not UTF-8.
    parsed = _read(tmp_path, "borrower_name,amount\nJosé,100\n", encoding="cp1252")
    assert parsed.file_error is None
    assert parsed.rows[0].values["borrower_name"] == "josé"


def test_semicolon_delimited_file_is_read(tmp_path):
    parsed = _read(tmp_path, "borrower_name;amount;giving_date\nalice;100;2026-01-15\n")
    assert parsed.file_error is None
    assert parsed.rows[0].values["amount"] == 100


def test_xlsx_datetime_cells_become_dates_and_numeric_ref_ids_are_text(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Borrower Name", "Amount", "Giving Date", "Reference ID"])
    ws.append(["Alice", 1500, datetime(2026, 1, 15, 0, 0), 12345])
    path = tmp_path / "in.xlsx"
    wb.save(path)

    parsed = CsvImportService().read(SpreadsheetSource(path.name, path.read_bytes()))
    row = parsed.rows[0]
    assert type(row.values["giving_date"]) is date  # not a datetime: StatusEngine compares to date
    assert row.values["reference_id"] == "12345"
    assert row.values["amount"] == 1500
