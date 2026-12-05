"""Wave 3, lane W-I: `GET /api/loans/export` and the formula-injection guard (CWE-1236).

The guard lives in ONE writer (`infrastructure/csv/export_service.py`) that the desktop's
`ExportLoans` and the API both use. Every one of the six characters (`=`, `+`, `-`, `@`, a tab,
a carriage return) is tested for both formats and on both paths, so a writer that skips the guard
for one format or one caller fails by name.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import secrets
import tempfile
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.use_cases.data.export_loans import CSV_TYPE, XLSX_TYPE, ExportLoans
from loan_manager.container import Container
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import LoanStatus
from loan_manager.infrastructure.csv.export_service import (
    FORMULA_PREFIXES,
    CsvExportService,
    guard_cell,
)
from loan_manager.infrastructure.database.session import DatabaseSession
from openpyxl import load_workbook
from sqlalchemy import event

TODAY = date(2026, 5, 15)
NOW = datetime(2026, 5, 1)
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
NAME = "zorbaxquill"
GROUP = "wendelmarsh"
AMOUNT = 7654321

# The six characters the guard must catch, by name for the test ids.
SIX = {"=": "equals", "+": "plus", "-": "minus", "@": "at", "\t": "tab", "\r": "carriage-return"}
CHARS = list(SIX)
CHAR_IDS = list(SIX.values())
FORMATS = ["csv", "xlsx"]
PATHS = ["desktop", "api"]
EXPECTED_HEADER = [
    "reference_id", "borrower_name", "borrower_group", "depositor_name", "depositor_group",
    "amount", "giving_date", "due_date", "status", "is_active",
]


def make_loan(ref, name="ravi kumar", group="sharma", depositor="meera iyer", dgroup=None,
              amount=100000, active=True) -> Loan:
    return Loan(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=name,
        borrower_group=group,
        depositor_name=depositor,
        depositor_group=dgroup,
        amount=Money(amount),
        giving_date=date(2026, 5, 1),
        due_period=None,
        due_date=date(2026, 9, 15),
        status=LoanStatus.ACTIVE if active else LoanStatus.PAIDOFF,
        is_active=active,
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.clock = FixedClock(TODAY)
    provider = container.identity_provider()
    passwords = {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        uid = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(uid, "org-1", "Test Org", role, True))
    app = create_app(container, extra_routers=service_routers())
    s = SimpleNamespace(container=container, app=app)
    s.client = TestClient(app, raise_server_exceptions=False)
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    s.seed = lambda *loans: _seed(container, loans)
    yield s
    container.shutdown()


def _seed(container, loans) -> None:
    with container.get_uow() as uow:
        for loan in loans:
            uow.loans.add(loan)
        uow.commit()


def read_csv(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))


def read_xlsx(data: bytes):
    return load_workbook(io.BytesIO(data)).active


def export_via(stack, path: str, fmt: str) -> bytes:
    if path == "desktop":
        return ExportLoans(stack.container.get_uow).execute(format=fmt).data
    r = stack.client.get(f"/api/loans/export?format={fmt}", headers=stack.auth())
    assert r.status_code == 200, r.text
    return r.content


def cells(data: bytes, fmt: str) -> list[list]:
    """The header and every row as plain values."""
    if fmt == "csv":
        return read_csv(data)
    return [[c.value for c in row] for row in read_xlsx(data).iter_rows()]


# ---- the guard itself -------------------------------------------------------------------------


def test_the_guard_knows_exactly_the_six_characters():
    assert set(FORMULA_PREFIXES) == set(CHARS) and len(FORMULA_PREFIXES) == 6


@pytest.mark.parametrize("char", CHARS, ids=CHAR_IDS)
def test_guard_cell_puts_a_quote_in_front_of_each_of_the_six_characters(char):
    assert guard_cell(f"{char}cmd|' /C calc'!A0") == f"'{char}cmd|' /C calc'!A0"


@pytest.mark.parametrize("text", ["", "plain", "a=b", "x+y", "name-with-dash", "a@b", " =x", "'=x",
                                  "2026-05-01", "0", "١"])
def test_guard_cell_leaves_every_other_text_alone(text):
    assert guard_cell(text) == text


# ---- the six characters x both formats x both paths -------------------------------------------


@pytest.mark.parametrize("char", CHARS, ids=CHAR_IDS)
@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("path", PATHS)
def test_a_cell_that_starts_with_a_formula_character_is_quoted_in_every_format_and_path(
    stack, path, fmt, char
):
    stack.seed(make_loan("2026_05_001", name=f"{char}cmd", group=f"{char}grp",
                         depositor=f"{char}dep", dgroup=f"{char}dgrp"))

    rows = cells(export_via(stack, path, fmt), fmt)

    assert rows[0] == EXPECTED_HEADER
    (loan,) = rows[1:]
    expected = [f"'{char}{tail}" for tail in ("cmd", "grp", "dep", "dgrp")]
    got = loan[1:5]
    if fmt == "xlsx" and char == "\r":
        # an XML reader turns a lone carriage return into a line feed; the quote is what counts
        got = [c.replace("\n", "\r", 1) if c[1:2] == "\n" else c for c in got]
    assert got == expected


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("path", PATHS)
def test_a_formula_in_a_cell_is_never_a_formula_in_the_file(stack, path, fmt):
    stack.seed(make_loan("2026_05_001", name="=HYPERLINK(\"http://x\",\"y\")"))

    data = export_via(stack, path, fmt)

    if fmt == "xlsx":
        for row in read_xlsx(data).iter_rows():
            for cell in row:
                assert cell.data_type != "f", cell.coordinate
    else:
        assert b",=HYPERLINK" not in data and b"\"=HYPERLINK" not in data


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("path", PATHS)
def test_text_that_does_not_start_with_a_formula_character_and_every_number_is_untouched(
    stack, path, fmt
):
    stack.seed(make_loan("2026_05_001", name="a=b", group="x+y", depositor="p-q", dgroup="m@n",
                         amount=123456))

    (loan,) = cells(export_via(stack, path, fmt), fmt)[1:]

    assert loan == ["2026_05_001", "a=b", "x+y", "p-q", "m@n", "123456", "2026-05-01",
                    "2026-09-15", "Active", "True"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_the_two_formats_and_both_paths_carry_the_same_cells(stack, fmt):
    stack.seed(make_loan("2026_05_001", name="=x"), make_loan("2026_05_002", name="sita rao"))

    desktop = cells(export_via(stack, "desktop", fmt), fmt)
    assert desktop == cells(export_via(stack, "api", fmt), fmt)


@pytest.mark.parametrize("char", CHARS, ids=CHAR_IDS)
def test_the_file_writers_that_take_a_path_guard_too(tmp_path, char):
    loans = [SimpleNamespace(
        reference_id="2026_05_001", borrower_name=f"{char}b", borrower_group=f"{char}g",
        depositor_name=f"{char}d", depositor_group=f"{char}dg", amount=5,
        giving_date=date(2026, 5, 1), due_date=None, status="Active", is_active=True,
    )]
    service = CsvExportService()

    service.write_loans(loans, str(tmp_path / "out" / "a.csv"))
    service.write_loans_xlsx(loans, str(tmp_path / "out" / "a.xlsx"))

    from_csv = read_csv((tmp_path / "out" / "a.csv").read_bytes())[1]
    sheet = read_xlsx((tmp_path / "out" / "a.xlsx").read_bytes())
    from_xlsx = [c.value for c in next(iter(sheet.iter_rows(min_row=2)))]
    assert from_csv[1:5] == [f"'{char}{t}" for t in ("b", "g", "d", "dg")]
    assert from_xlsx[5] == "5" and from_xlsx[7] in ("", None)
    assert all(c.startswith("'") for c in from_xlsx[1:5])


@pytest.mark.parametrize("char", CHARS, ids=CHAR_IDS)
def test_the_report_writer_guards_the_names_it_writes(tmp_path, char):
    record = SimpleNamespace(**{f: None for f in CsvExportService.REPORT_FIELDS})
    record.reference_id = "2026_05_001"
    record.borrower_name = f"{char}b"
    record.depositor_name = f"{char}d"
    record.depositor_group = f"{char}dg"
    record.amount = 7

    CsvExportService().write_report(SimpleNamespace(records=[record]), str(tmp_path / "r.csv"))

    header, line = read_csv((tmp_path / "r.csv").read_bytes())
    named = dict(zip(header, line, strict=True))
    assert (named["borrower_name"], named["depositor_name"], named["depositor_group"]) == (
        f"'{char}b", f"'{char}d", f"'{char}dg",
    )
    assert named["amount"] == "7"


# ---- the route -------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", FORMATS)
def test_export_gives_a_file_with_a_type_a_name_and_a_length(stack, fmt):
    stack.seed(make_loan("2026_05_001"), make_loan("2026_05_002", name="sita rao"))

    r = stack.client.get(f"/api/loans/export?format={fmt}", headers=stack.auth())

    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == (CSV_TYPE if fmt == "csv" else XLSX_TYPE)
    assert re.fullmatch(
        rf'attachment; filename="loans_export_\d{{8}}_\d{{6}}\.{fmt}"',
        r.headers["content-disposition"],
    )
    assert int(r.headers["content-length"]) == len(r.content)
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    rows = cells(r.content, fmt)
    assert rows[0] == EXPECTED_HEADER
    assert [row[0] for row in rows[1:]] == ["2026_05_001", "2026_05_002"]


def test_export_defaults_to_csv(stack):
    stack.seed(make_loan("2026_05_001"))

    r = stack.client.get("/api/loans/export", headers=stack.auth())

    assert r.headers["content-type"].startswith(CSV_TYPE)
    assert read_csv(r.content)[0] == EXPECTED_HEADER


def test_export_holds_the_active_loans_only(stack):
    stack.seed(make_loan("2026_05_001"), make_loan("2026_05_002", active=False))

    rows = read_csv(stack.client.get("/api/loans/export", headers=stack.auth()).content)

    assert [row[0] for row in rows[1:]] == ["2026_05_001"]


def test_an_empty_book_exports_the_header_alone(stack):
    r = stack.client.get("/api/loans/export?format=xlsx", headers=stack.auth())

    assert r.status_code == 200 and cells(r.content, "xlsx") == [EXPECTED_HEADER]


@pytest.mark.parametrize("role", list(EMAILS))
@pytest.mark.parametrize("fmt", FORMATS)
def test_every_role_may_export_a_viewer_too(stack, role, fmt):
    stack.seed(make_loan("2026_05_001"))

    r = stack.client.get(f"/api/loans/export?format={fmt}", headers=stack.auth(role))

    assert r.status_code == 200 and len(cells(r.content, fmt)) == 2


def test_export_without_a_token_is_401(stack):
    stack.seed(make_loan("2026_05_001"))

    r = stack.client.get("/api/loans/export")

    assert r.status_code == 401 and r.json()["code"] == "invalid_token"
    assert b"2026_05_001" not in r.content


@pytest.mark.parametrize("bad", ["pdf", "XLSX", "", "csv,xlsx", "%3Cscript%3E"])
def test_an_unknown_format_is_422_and_never_echoed(stack, bad):
    r = stack.client.get(f"/api/loans/export?format={bad}", headers=stack.auth())

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert r.json()["errors"][0]["loc"] == ["query", "format"]
    assert "script" not in r.text


def test_the_export_path_is_not_taken_for_a_reference_id(stack):
    r = stack.client.get("/api/loans/export", headers=stack.auth())

    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert stack.client.get("/api/loans/2026_05_404", headers=stack.auth()).status_code == 404


# ---- the export opens no temporary file and holds the line on queries -------------------------


def test_an_export_builds_the_file_in_memory(stack, monkeypatch):
    stack.seed(make_loan("2026_05_001"))
    headers = stack.auth()  # signing in writes the key file once: before the guard goes up

    def refuse(*args, **kwargs):
        raise AssertionError("a temporary file was opened")

    for name in ("SpooledTemporaryFile", "TemporaryFile", "NamedTemporaryFile", "mkstemp",
                 "mkdtemp", "TemporaryDirectory"):
        monkeypatch.setattr(tempfile, name, refuse)

    for fmt in FORMATS:
        got = stack.client.get(f"/api/loans/export?format={fmt}", headers=headers)
        assert got.status_code == 200
        assert ExportLoans(stack.container.get_uow).execute(format=fmt).data


def _selects(stack, request) -> int:
    engine = DatabaseSession.get_engine()
    seen: list[str] = []

    def spy(conn, cursor, statement, *a):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    try:
        request()
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    return sum(1 for s in seen if s.lstrip().upper().startswith("SELECT"))


def test_export_query_count_is_exact_and_does_not_grow_with_the_rows(stack):
    headers = stack.auth()
    stack.seed(make_loan("2026_05_001"))
    small = _selects(stack, lambda: stack.client.get("/api/loans/export", headers=headers))
    stack.seed(*[make_loan(f"2026_05_{n:03d}", name=f"name {n}") for n in range(2, 60)])
    big = _selects(
        stack, lambda: stack.client.get("/api/loans/export?format=xlsx", headers=headers)
    )

    assert small == big == 2  # the membership lookup, and ONE read of the loan book


# ---- the server log and the error bodies never hold a name or an amount -------------------------


def test_the_server_log_and_the_error_bodies_of_the_export_hold_no_name_group_or_amount(
    stack, caplog
):
    stack.seed(make_loan("2026_05_001", name=NAME, group=GROUP, amount=AMOUNT))
    bodies = []
    with caplog.at_level(logging.DEBUG):
        for query in ("", "?format=xlsx", "?format=pdf", "?format=csv&format=pdf"):
            bodies.append(stack.client.get(f"/api/loans/export{query}", headers=stack.auth()))
        bodies.append(stack.client.get("/api/loans/export"))  # no token
    text = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records).lower()

    assert text
    for banned in (NAME, GROUP, str(AMOUNT)):
        assert banned not in text
        for r in bodies:
            if r.status_code >= 400:
                assert banned.encode() not in r.content.lower()
    assert NAME.encode() in bodies[0].content  # the file is the one place the data goes
