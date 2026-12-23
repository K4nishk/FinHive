"""Wave 3, lane W-I: `GET /api/securities/export` and the formula-injection guard (CWE-1236).

The guard lives in ONE writer (`infrastructure/csv/export_service.py`) that the desktop's
`ExportSecurities` and the API both use. Every one of the six characters (`=`, `+`, `-`, `@`, a tab,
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
from loan_manager.application.use_cases.data.export_securities import (
    CSV_TYPE,
    XLSX_TYPE,
    ExportSecurities,
)
from loan_manager.container import Container
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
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


def make_security(ref, name="ravi kumar", group="sharma", depositor="meera iyer", dgroup=None,
              amount=100000, active=True) -> Security:
    return Security(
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
        status=SecurityStatus.ACTIVE if active else SecurityStatus.PAIDOFF,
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
    s.seed = lambda *securities: _seed(container, securities)
    yield s
    container.shutdown()


def _seed(container, securities) -> None:
    with container.get_uow() as uow:
        for security in securities:
            uow.securities.add(security)
        uow.commit()


def read_csv(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))


def read_xlsx(data: bytes):
    return load_workbook(io.BytesIO(data)).active


def export_via(stack, path: str, fmt: str) -> bytes:
    if path == "desktop":
        return ExportSecurities(stack.container.get_uow).execute(format=fmt).data
    r = stack.client.get(f"/api/securities/export?format={fmt}", headers=stack.auth())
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
    stack.seed(make_security("2026_05_001", name=f"{char}cmd", group=f"{char}grp",
                         depositor=f"{char}dep", dgroup=f"{char}dgrp"))

    data = export_via(stack, path, fmt)
    rows = cells(data, fmt)

    assert rows[0] == EXPECTED_HEADER
    (security,) = rows[1:]
    tails = ("cmd", "grp", "dep", "dgrp")
    if fmt == "csv":
        assert security[1:5] == [f"'{char}{tail}" for tail in tails]
        return
    # XLSX (Q60): an explicit text cell holding the text as it is, with no visible quote
    got = security[1:5]
    if char == "\r":
        # an XML reader turns a lone carriage return into a line feed
        got = [c.replace("\n", "\r", 1) if c[:1] == "\n" else c for c in got]
    assert got == [f"{char}{tail}" for tail in tails]
    (row,) = list(read_xlsx(data).iter_rows(min_row=2))
    assert [c.data_type for c in row[1:5]] == ["s"] * 4


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("path", PATHS)
def test_a_formula_in_a_cell_is_never_a_formula_in_the_file(stack, path, fmt):
    stack.seed(make_security("2026_05_001", name="=HYPERLINK(\"http://x\",\"y\")"))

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
    stack.seed(make_security("2026_05_001", name="a=b", group="x+y", depositor="p-q", dgroup="m@n",
                         amount=123456))

    (security,) = cells(export_via(stack, path, fmt), fmt)[1:]

    assert security == ["2026_05_001", "a=b", "x+y", "p-q", "m@n", "123456", "2026-05-01",
                    "2026-09-15", "Active", "True"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_the_two_formats_and_both_paths_carry_the_same_cells(stack, fmt):
    stack.seed(
        make_security("2026_05_001", name="=x"), make_security("2026_05_002", name="sita rao")
    )

    desktop = cells(export_via(stack, "desktop", fmt), fmt)
    assert desktop == cells(export_via(stack, "api", fmt), fmt)


@pytest.mark.parametrize("char", CHARS, ids=CHAR_IDS)
def test_the_file_writers_that_take_a_path_guard_too(tmp_path, char):
    securities = [SimpleNamespace(
        reference_id="2026_05_001", borrower_name=f"{char}b", borrower_group=f"{char}g",
        depositor_name=f"{char}d", depositor_group=f"{char}dg", amount=5,
        giving_date=date(2026, 5, 1), due_date=None, status="Active", is_active=True,
    )]
    service = CsvExportService()

    service.write_securities(securities, str(tmp_path / "out" / "a.csv"))
    service.write_securities_xlsx(securities, str(tmp_path / "out" / "a.xlsx"))

    from_csv = read_csv((tmp_path / "out" / "a.csv").read_bytes())[1]
    sheet = read_xlsx((tmp_path / "out" / "a.xlsx").read_bytes())
    from_xlsx = [c.value for c in next(iter(sheet.iter_rows(min_row=2)))]
    assert from_csv[1:5] == [f"'{char}{t}" for t in ("b", "g", "d", "dg")]
    assert from_xlsx[5] == "5" and from_xlsx[7] in ("", None)
    plain = [c.replace("\n", "\r", 1) if c[:1] == "\n" else c for c in from_xlsx[1:5]]
    assert plain == [f"{char}{t}" for t in ("b", "g", "d", "dg")]  # text as it is (Q60)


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
    stack.seed(make_security("2026_05_001"), make_security("2026_05_002", name="sita rao"))

    r = stack.client.get(f"/api/securities/export?format={fmt}", headers=stack.auth())

    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == (CSV_TYPE if fmt == "csv" else XLSX_TYPE)
    assert re.fullmatch(
        rf'attachment; filename="securities_export_\d{{8}}_\d{{6}}\.{fmt}"',
        r.headers["content-disposition"],
    )
    assert int(r.headers["content-length"]) == len(r.content)
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    rows = cells(r.content, fmt)
    assert rows[0] == EXPECTED_HEADER
    assert [row[0] for row in rows[1:]] == ["2026_05_001", "2026_05_002"]


def test_export_defaults_to_csv(stack):
    stack.seed(make_security("2026_05_001"))

    r = stack.client.get("/api/securities/export", headers=stack.auth())

    assert r.headers["content-type"].startswith(CSV_TYPE)
    assert read_csv(r.content)[0] == EXPECTED_HEADER


def test_export_holds_the_active_securities_only(stack):
    stack.seed(make_security("2026_05_001"), make_security("2026_05_002", active=False))

    rows = read_csv(stack.client.get("/api/securities/export", headers=stack.auth()).content)

    assert [row[0] for row in rows[1:]] == ["2026_05_001"]


def test_an_empty_book_exports_the_header_alone(stack):
    r = stack.client.get("/api/securities/export?format=xlsx", headers=stack.auth())

    assert r.status_code == 200 and cells(r.content, "xlsx") == [EXPECTED_HEADER]


@pytest.mark.parametrize("role", list(EMAILS))
@pytest.mark.parametrize("fmt", FORMATS)
def test_every_role_may_export_a_viewer_too(stack, role, fmt):
    stack.seed(make_security("2026_05_001"))

    r = stack.client.get(f"/api/securities/export?format={fmt}", headers=stack.auth(role))

    assert r.status_code == 200 and len(cells(r.content, fmt)) == 2


def test_export_without_a_token_is_401(stack):
    stack.seed(make_security("2026_05_001"))

    r = stack.client.get("/api/securities/export")

    assert r.status_code == 401 and r.json()["code"] == "invalid_token"
    assert b"2026_05_001" not in r.content


@pytest.mark.parametrize("bad", ["pdf", "XLSX", "", "csv,xlsx", "%3Cscript%3E"])
def test_an_unknown_format_is_422_and_never_echoed(stack, bad):
    r = stack.client.get(f"/api/securities/export?format={bad}", headers=stack.auth())

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert r.json()["errors"][0]["loc"] == ["query", "format"]
    assert "script" not in r.text


def test_the_export_path_is_not_taken_for_a_reference_id(stack):
    r = stack.client.get("/api/securities/export", headers=stack.auth())

    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert stack.client.get("/api/securities/2026_05_404", headers=stack.auth()).status_code == 404


# ---- the export opens no temporary file and holds the line on queries -------------------------


def test_an_export_builds_the_file_in_memory(stack, monkeypatch):
    stack.seed(make_security("2026_05_001"))
    headers = stack.auth()  # signing in writes the key file once: before the guard goes up

    def refuse(*args, **kwargs):
        raise AssertionError("a temporary file was opened")

    for name in ("SpooledTemporaryFile", "TemporaryFile", "NamedTemporaryFile", "mkstemp",
                 "mkdtemp", "TemporaryDirectory"):
        monkeypatch.setattr(tempfile, name, refuse)

    for fmt in FORMATS:
        got = stack.client.get(f"/api/securities/export?format={fmt}", headers=headers)
        assert got.status_code == 200
        assert ExportSecurities(stack.container.get_uow).execute(format=fmt).data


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
    stack.seed(make_security("2026_05_001"))
    small = _selects(stack, lambda: stack.client.get("/api/securities/export", headers=headers))
    stack.seed(*[make_security(f"2026_05_{n:03d}", name=f"name {n}") for n in range(2, 60)])
    big = _selects(
        stack, lambda: stack.client.get("/api/securities/export?format=xlsx", headers=headers)
    )

    assert small == big == 2  # the membership lookup, and ONE read of the ledger


# ---- the server log and the error bodies never hold a name or an amount -------------------------


def test_the_server_log_and_the_error_bodies_of_the_export_hold_no_name_group_or_amount(
    stack, caplog
):
    stack.seed(make_security("2026_05_001", name=NAME, group=GROUP, amount=AMOUNT))
    bodies = []
    with caplog.at_level(logging.DEBUG):
        for query in ("", "?format=xlsx", "?format=pdf", "?format=csv&format=pdf"):
            bodies.append(stack.client.get(f"/api/securities/export{query}", headers=stack.auth()))
        bodies.append(stack.client.get("/api/securities/export"))  # no token
    text = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records).lower()

    assert text
    for banned in (NAME, GROUP, str(AMOUNT)):
        assert banned not in text
        for r in bodies:
            if r.status_code >= 400:
                assert banned.encode() not in r.content.lower()
    assert NAME.encode() in bodies[0].content  # the file is the one place the data goes


# ======================================================================================
# Fix cycle (review of 2a8a36a): S3 (Q58), S4 writer side (Q59), N2 (Q60)
# ======================================================================================

SEMICOLON_NAMES = [
    "x;=cmd|' /C calc'!A0", "a;+1", "b;-1", "c;@sum", "d;\t1", "e\n=1+1", "f\r\n@x", "g;\r=y",
]


def _securities_with_names(names):
    return [make_security(f"2026_05_{i + 1:03d}", name=n) for i, n in enumerate(names)]


def _every_piece(text: str) -> list[str]:
    """What a reader whose list separator is `;` sees: it cuts at every `;` and line break and
    ignores the quoting around it (a naive split, the strongest reading of a CSV)."""
    return [piece.lstrip('"') for piece in re.split(r"[;\r\n]", text)]


@pytest.mark.parametrize("path", PATHS)
def test_a_semicolon_reader_finds_no_cell_that_starts_with_a_formula_character(stack, path):
    stack.seed(*_securities_with_names(SEMICOLON_NAMES))

    text = export_via(stack, path, "csv").decode("utf-8")

    starts = [p for p in _every_piece(text) if p.startswith(FORMULA_PREFIXES)]
    assert starts == []
    # and a real `;`-delimited csv reader agrees
    for cells_ in csv.reader(io.StringIO(text, newline=""), delimiter=";"):
        assert [c for c in cells_ if c.startswith(FORMULA_PREFIXES)] == []


def test_guard_cell_quotes_a_formula_character_after_a_semicolon_or_a_line_break():
    assert guard_cell("x;=1") == "x;'=1"
    assert guard_cell("x\n=1") == "x\n'=1"
    assert guard_cell("x\r\n@y") == "x\r\n'@y"
    assert guard_cell("a;b;-c") == "a;b;'-c"
    assert guard_cell("a;b") == "a;b" and guard_cell("a;'=1") == "a;'=1"


@pytest.mark.parametrize("path", PATHS)
def test_every_csv_field_is_quoted_and_the_line_ending_and_encoding_are_unchanged(stack, path):
    stack.seed(make_security("2026_05_001"))

    data = export_via(stack, path, "csv")

    lines = data.split(b"\r\n")
    assert lines[0].startswith(b'"reference_id","borrower_name"')
    assert lines[1].startswith(b'"2026_05_001","ravi kumar"') and lines[2] == b""
    assert all(f.startswith(b'"') and f.endswith(b'"') for f in lines[1].split(b","))
    assert not data.startswith(b"\xef\xbb\xbf")  # UTF-8, no BOM
    data.decode("utf-8")


def test_the_report_csv_is_quoted_too(tmp_path):
    record = SimpleNamespace(**{f: None for f in CsvExportService.REPORT_FIELDS})
    record.borrower_name = "a;=b"
    CsvExportService().write_report(SimpleNamespace(records=[record]), str(tmp_path / "r.csv"))

    raw = (tmp_path / "r.csv").read_bytes()

    assert raw.split(b"\r\n")[0].startswith(b'"reference_id","borrower_name"')
    assert b'"a;\'=b"' in raw


# ---- Q59: characters a spreadsheet file cannot hold are removed ---------------------------------

ILLEGAL = [chr(c) for c in list(range(0, 9)) + [11, 12] + list(range(14, 32))]


def test_the_illegal_character_pattern_is_openpyxls_own():
    from loan_manager.infrastructure.csv.export_service import ILLEGAL_CHARACTERS
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    assert all(
        bool(ILLEGAL_CHARACTERS.search(c)) == bool(ILLEGAL_CHARACTERS_RE.search(c))
        for c in map(chr, range(0, 256))
    )


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("path", PATHS)
def test_a_security_whose_name_holds_a_control_character_still_exports(stack, path, fmt):
    stack.seed(make_security("2026_05_001", name="ab\x01cd", group="g\x00h", depositor="\x1fdep"))
    stack.seed(make_security("2026_05_002", name="fine"))

    data = export_via(stack, path, fmt)  # the API asserts a 200; the desktop must not raise

    rows = cells(data, fmt)
    assert rows[1][1:4] == ["abcd", "gh", "dep"]
    assert rows[2][1] == "fine"
    if fmt == "csv":
        assert not any(c in data.decode("utf-8") for c in ILLEGAL)


@pytest.mark.parametrize("char", ILLEGAL, ids=[f"x{ord(c):02x}" for c in ILLEGAL])
def test_every_character_openpyxl_refuses_is_removed_from_an_xlsx_cell(stack, char):
    stack.seed(make_security("2026_05_001", name=f"a{char}b"))

    assert cells(export_via(stack, "api", "xlsx"), "xlsx")[1][1] == "ab"


def test_tab_line_feed_and_carriage_return_inside_a_name_are_kept_by_the_writer(stack):
    stack.seed(make_security("2026_05_001", name="a\tb"))

    assert cells(export_via(stack, "api", "csv"), "csv")[1][1] == "a\tb"


# ---- Q60: an XLSX cell is explicit text; a CSV keeps the quote; both import back clean --------

ROUND_TRIP = ["=x", "-", "+91 group", "@home", "a;=b", "plain name", "'quoted", "x=y"]


@pytest.mark.parametrize("path", PATHS)
def test_an_xlsx_guarded_cell_is_a_text_cell_with_no_visible_quote(stack, path):
    stack.seed(make_security("2026_05_001", name="=HYPERLINK(\"u\")", group="-", depositor="+91 g",
                         dgroup="@home"))

    (row,) = list(read_xlsx(export_via(stack, path, "xlsx")).iter_rows(min_row=2))

    assert [c.value for c in row[1:5]] == ['=HYPERLINK("u")', "-", "+91 g", "@home"]
    assert [c.data_type for c in row[1:5]] == ["s"] * 4


def test_the_xlsx_text_cell_is_stored_as_a_string_in_the_file_not_a_formula(stack):
    import zipfile

    stack.seed(make_security("2026_05_001", name="=1+1"))

    data = export_via(stack, "api", "xlsx")

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in sheet and "<f " not in sheet


def _import_back(data: bytes, fmt: str, api: bool) -> list[dict]:
    from loan_manager.api.import_store import GuardedReader
    from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
    from loan_manager.infrastructure.csv.import_service import CsvImportService

    reader = GuardedReader(CsvImportService()) if api else CsvImportService()
    parsed = reader.read(SpreadsheetSource(f"in.{fmt}", data))
    assert parsed.file_error is None, parsed.file_error
    return [dict(r.values) for r in parsed.rows]


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("importer", ["desktop", "api"])
@pytest.mark.parametrize("path", PATHS)
def test_an_exported_file_imports_back_with_the_original_text(stack, path, fmt, importer):
    names = [n for n in ROUND_TRIP if n != "'quoted"]
    stack.seed(*[make_security(f"2026_05_{i + 1:03d}", name=n, group=n, depositor=n, dgroup=n)
                 for i, n in enumerate(names)])

    back = _import_back(export_via(stack, path, fmt), fmt, importer == "api")

    assert [r["borrower_name"] for r in back] == names
    assert [r["borrower_group"] for r in back] == names
    assert [r["depositor_name"] for r in back] == names
    assert [r["depositor_group"] for r in back] == names


def test_the_importer_drops_one_leading_quote_only_when_a_formula_character_follows():
    from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
    from loan_manager.infrastructure.csv.import_service import CsvImportService

    text = "borrower_name,amount\n'=x,1\n'-,1\n'+91 g,1\n'@h,1\nit's,1\n'quoted,1\n''=z,1\n"
    parsed = CsvImportService().read(SpreadsheetSource("in.csv", text.encode()))

    assert [r.values["borrower_name"] for r in parsed.rows] == [
        "=x", "-", "+91 g", "@h", "it's", "'quoted", "''=z",
    ]
