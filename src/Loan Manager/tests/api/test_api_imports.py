"""Wave 3, lane W-I: the import routes, through the real Container on a throwaway ledger.

Per route (wave 2's definition of done): the happy path and its body, each refusal with its
stable code, a role test at the API (a viewer gets 403, no token 401), nothing written on a
refusal, and a raw scan of the server log, the error bodies and the preview for cell text, names
and amounts. The preview lives in memory only: no test below lets a file reach the disk.

Fixed clock: TODAY. The ledger holds A to E (E archived) and its month counter stands at 5, as a
ledger that minted them would leave it.
"""

from __future__ import annotations

import csv
import io
import logging
import secrets
import tempfile
import threading
import zipfile
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import import_store as import_store_module
from loan_manager.api.app import create_app, service_routers
from loan_manager.api.import_store import PREVIEW_TTL_SECONDS, ImportStore
from loan_manager.application.dtos.loan_dto import LoanCreateDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.interfaces.spreadsheet import SpreadsheetSource
from loan_manager.application.use_cases.loans.create_loan import CreateLoan
from loan_manager.application.use_cases.loans.delete_loan import DeleteLoan
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.undo_approved_report import UndoApprovedReport
from loan_manager.container import Container
from loan_manager.domain.entities.loan import Loan
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import CalculationMode, LoanStatus, ReportStatus
from loan_manager.infrastructure.database.models import LoanModel
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.recovery.backup_service import BackupService
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService
from openpyxl import Workbook

TODAY = date(2026, 5, 15)
NOW = datetime(2026, 5, 1)
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
# Fake NPI and cell text that must never come back in a response or a log line.
NAME = "zorbaxquill"
GROUP = "wendelmarsh"
AMOUNT = 7654321
CANARY = "canarycell"

A, B, C, D, E = (f"2026_05_{n:03d}" for n in range(1, 6))
ARCHIVED = E
SEED = [
    (A, "ravi kumar", "sharma", "meera iyer", "iyer", 100000, date(2026, 5, 1), date(2026, 9, 15)),
    (B, "sita rao", "sharma", "meera iyer", None, 200000, date(2026, 1, 1), date(2026, 4, 1)),
    (C, "anil das", "das", "john dsouza", None, 300000, date(2026, 2, 1), None),
    (D, "zoya khan", "das", "john dsouza", "dsouza", 400000, date(2026, 4, 1), date(2026, 8, 1)),
    (E, "omar sheikh", "khan", "meera iyer", None, 500000, date(2026, 1, 1), date(2026, 3, 1)),
]
HEADER = [
    "borrower_name", "borrower_group", "amount", "giving_date",
    "depositor_name", "depositor_group", "due_date", "reference_id",
]


def _loan(row) -> Loan:
    ref, b, bg, d, dg, amount, giving, due = row
    return Loan(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=b,
        borrower_group=bg,
        depositor_name=d,
        depositor_group=dg,
        amount=Money(amount),
        giving_date=giving,
        due_period=None,
        due_date=due,
        status=LoanStatus.PAIDOFF if ref == ARCHIVED else LoanStatus.ACTIVE,
        is_active=ref != ARCHIVED,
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
    with container.get_uow() as uow:
        for row in SEED:
            uow.loans.add(_loan(row))
        uow.loan_meta.raise_last_order("2026_05", 5)
        uow.commit()

    class Stack:
        pass

    s = Stack()
    s.container = container
    s.app = create_app(container, extra_routers=service_routers())
    s.client = TestClient(s.app, raise_server_exceptions=False)
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


# ---- helpers ---------------------------------------------------------------------------------


def row(
    name="priya nair", group="nair fund", amount="250000", giving="2026-05-10",
    depositor="ketan shah", depositor_group="shah trust", due="2026-11-10", ref="",
) -> list[str]:
    return [name, group, amount, giving, depositor, depositor_group, due, ref]


def csv_file(*rows, header=HEADER) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode()


def xlsx_file(*rows, header=HEADER) -> bytes:
    wb = Workbook()
    wb.active.append(header)
    for r in rows:
        wb.active.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def upload(stack, data: bytes, name="loans.csv", role=Role.OWNER, headers=None, **kw):
    return stack.client.post(
        "/api/imports",
        files={"file": (name, data, "application/octet-stream")},
        headers=headers or stack.auth(role),
        **kw,
    )


def preview(stack, *rows, role=Role.OWNER, **kw) -> dict:
    r = upload(stack, csv_file(*rows), role=role, **kw)
    assert r.status_code == 201, r.text
    return r.json()


def commit(stack, import_id: str, role=Role.OWNER, headers=None):
    return stack.client.post(
        f"/api/imports/{import_id}/commit", headers=headers or stack.auth(role)
    )


def ledger(stack) -> list[tuple]:
    """Every loan row, archived included, as plain values: what a refused write must not move."""
    with stack.container.get_uow() as uow:
        rows = uow.session.query(LoanModel).order_by(LoanModel.reference_id).all()
        return [
            (
                r.reference_id, r.row_version, r.borrower_name, r.borrower_group,
                r.depositor_name, r.depositor_group, r.amount, r.giving_date, r.due_date,
                r.status, r.is_active,
            )
            for r in rows
        ]


def refs(stack) -> list[str]:
    return [r[0] for r in ledger(stack)]


def loan_row(stack, ref):
    return next(r for r in ledger(stack) if r[0] == ref)


def pending_reports(stack):
    with stack.container.get_uow() as uow:
        return uow.reports.get_all_pending()


def counter(stack, key="2026_05"):
    with stack.container.get_uow() as uow:
        return uow.loan_meta.get_last_order(key)


def approver(stack) -> ApproveReport:
    recovery, backup = RecoveryService(), BackupService()
    recovery.write = lambda op, data: None
    recovery.clear = lambda: None
    backup.create_backup = lambda: None
    return ApproveReport(
        stack.container.get_uow, recovery, backup, EventBus(), clock=stack.container.clock
    )


def store(stack) -> ImportStore:
    return stack.app.state.import_store


# ---- roles: every import route ---------------------------------------------------------------

ROUTES = ["upload", "commit", "delete"]


def send(stack, route, role=None, *, import_id="a" * 24, token=True):
    headers = stack.auth(role) if token else {}
    if route == "upload":
        files = {"file": ("loans.csv", csv_file(row()), "text/csv")}
        return stack.client.post("/api/imports", files=files, headers=headers)
    if route == "commit":
        return stack.client.post(f"/api/imports/{import_id}/commit", headers=headers)
    return stack.client.delete(f"/api/imports/{import_id}", headers=headers)


@pytest.mark.parametrize("route", ROUTES)
def test_a_viewer_gets_403_on_every_import_route_and_nothing_is_kept_or_written(stack, route):
    # a preview the owner made: even its own id must not be reachable by a viewer
    made = preview(stack, row())["import_id"]
    before = ledger(stack)

    r = send(stack, route, Role.VIEWER, import_id=made)

    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert ledger(stack) == before and len(store(stack)) == 1
    assert not pending_reports(stack)


@pytest.mark.parametrize("route", ROUTES)
def test_no_token_is_401_on_every_import_route(stack, route):
    before = ledger(stack)

    r = send(stack, route, token=False)

    assert r.status_code == 401 and r.json()["code"] == "invalid_token"
    assert ledger(stack) == before and len(store(stack)) == 0


@pytest.mark.parametrize("role", [Role.OWNER, Role.BOOKKEEPER])
def test_the_owner_and_the_bookkeeper_may_upload_commit_and_delete(stack, role):
    made = preview(stack, row(), role=role)
    assert commit(stack, made["import_id"], role).status_code == 200
    again = preview(stack, row(name="second one"), role=role)
    deleted = stack.client.delete(f"/api/imports/{again['import_id']}", headers=stack.auth(role))
    assert deleted.status_code == 204 and deleted.content == b""


@pytest.mark.parametrize("role", [Role.OWNER, Role.BOOKKEEPER])
def test_a_replacement_is_202_for_the_owner_and_for_the_bookkeeper(stack, role):
    made = preview(stack, row(ref=A), role=role)

    r = commit(stack, made["import_id"], role)

    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending"


def test_a_viewer_is_refused_before_the_body_is_read(stack):
    """A viewer who sends a malformed upload is told 403, not 422: the role comes first."""
    r = stack.client.post(
        "/api/imports", content=b"not multipart", headers=stack.auth(Role.VIEWER)
    )

    assert r.status_code == 403


# ---- upload: the preview ---------------------------------------------------------------------


def test_upload_gives_201_an_id_a_location_a_lifetime_and_a_preview_and_writes_nothing(stack):
    before = ledger(stack)

    r = upload(stack, csv_file(row(), row(name="second"), row(ref=A), row(ref=D, name="x y")))

    assert r.status_code == 201
    body = r.json()
    assert r.headers["location"] == f"/api/imports/{body['import_id']}"
    assert len(body["import_id"]) >= 24
    assert body["expires_in"] == 1800 == PREVIEW_TTL_SECONDS
    p = body["preview"]
    assert (p["total_new"], p["total_replace"], p["total_invalid"]) == (2, 2, 0)
    assert p["replace_sample"] == [A, D]
    assert p["columns_read"] == [
        "borrower_name", "borrower_group", "amount", "giving_date",
        "depositor_name", "depositor_group", "due_date", "reference_id",
    ]
    assert ledger(stack) == before and not pending_reports(stack)
    assert counter(stack) == 5


def test_upload_reads_an_xlsx_file_too(stack):
    r = upload(stack, xlsx_file(row(), row(ref=A)), name="Loans.XLSX")

    assert r.status_code == 201
    assert (r.json()["preview"]["total_new"], r.json()["preview"]["total_replace"]) == (1, 1)


def test_the_preview_holds_a_code_a_line_and_a_field_for_each_bad_row_never_its_text(stack):
    data = csv_file(
        row(),
        row(amount=f"12.5{CANARY}", name=f"{CANARY}name"),
        row(giving=f"{CANARY}date"),
        row(name=""),
        row(ref=f"{CANARY}-legacy"),
        header=[*HEADER[:-1], "reference_id"],
    )
    # a header the file invented, to prove headers are not echoed either
    data = data.replace(b"borrower_group", f"{CANARY}header".encode(), 1)

    r = upload(stack, data)

    assert r.status_code == 201
    p = r.json()["preview"]
    assert CANARY not in r.text and CANARY.upper() not in r.text
    assert p["total_invalid"] == 3
    assert p["problems"] == [
        {"code": "amount_not_number", "line": 3, "field": "amount"},
        {"code": "date_unreadable", "line": 4, "field": "giving_date"},
        {"code": "required_blank", "line": 5, "field": "borrower_name"},
    ]
    assert {"code": "legacy_reference_id", "line": 6, "field": "reference_id"} in p["notes"]
    assert p["ignored_columns"] == 1 and "borrower_group" not in p["columns_read"]
    assert p["problems_truncated"] is False


def test_the_columns_read_are_our_field_names_never_the_file_headers(stack):
    header = ["Name", "Amount (INR)", f"{CANARY} Start Date", "Ref No"]

    r = upload(stack, csv_file(["ravi", "1000", "2026-05-01", ""], header=header))

    assert r.status_code == 201
    p = r.json()["preview"]
    assert p["columns_read"] == ["borrower_name", "amount", "reference_id"]
    assert p["ignored_columns"] == 1  # the canary column is no field of ours
    for header_text in ("Name", "Amount (INR)", "Ref No", CANARY):
        assert header_text not in r.text


def test_a_long_list_of_bad_rows_is_cut_but_counted(stack):
    r = upload(stack, csv_file(*[row(amount="x") for _ in range(250)]))

    p = r.json()["preview"]
    assert p["total_invalid"] == 250 and len(p["problems"]) == 200
    assert p["problems_truncated"] is True


@pytest.mark.parametrize(
    ("data", "name", "code"),
    [
        (b"", "loans.csv", "file_empty"),
        (b"first,second\nx,1\n", "loans.csv", "header_unrecognised"),
        (b"borrower_name,note\nx,1\n", "loans.csv", "header_missing_required"),
        (b"borrower_name,amount\nx,\x81\x8d1\n", "loans.csv", "file_encoding"),
        (b"PK\x03\x04 not really a workbook", "loans.xlsx", "file_unreadable"),
    ],
)
def test_a_file_that_cannot_be_imported_at_all_is_422_with_its_code_and_is_not_kept(
    stack, data, name, code
):
    r = upload(stack, data, name=name)

    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["code"] == "validation_failed"
    assert body["errors"] == [{"loc": ["body", "file"], "code": code}]
    assert len(store(stack)) == 0 and not pending_reports(stack)


def test_a_file_with_a_header_and_no_rows_is_a_preview_of_nothing(stack):
    r = upload(stack, b"borrower_name,amount\n")

    assert r.status_code == 201
    p = r.json()["preview"]
    assert (p["total_new"], p["total_replace"], p["total_invalid"]) == (0, 0, 0)
    assert commit(stack, r.json()["import_id"]).json()["inserted"] == 0


def test_a_header_that_names_the_cells_is_never_echoed_in_a_file_refusal(stack):
    r = upload(stack, f"{CANARY}a,{CANARY}b\n1,2\n".encode())

    assert r.status_code == 422 and CANARY not in r.text


@pytest.mark.parametrize(
    ("kwargs", "status", "code", "field_code"),
    [
        ({"content": b"x", "headers": {"Content-Type": "application/json"}}, 415,
         "unsupported_media_type", None),
        ({"content": b"x", "headers": {"Content-Type": "multipart/form-data"}}, 415,
         "unsupported_media_type", None),
    ],
)
def test_a_body_that_is_not_multipart_is_415(stack, kwargs, status, code, field_code):
    headers = {**stack.auth(), **kwargs.pop("headers")}

    r = stack.client.post("/api/imports", headers=headers, **kwargs)

    assert r.status_code == status and r.json()["code"] == code


@pytest.mark.parametrize(
    ("files", "code"),
    [
        ({"other": ("loans.csv", b"a,b\n1,2\n", "text/csv")}, "unknown_part"),
        ({"file": ("notes.txt", b"a,b\n1,2\n", "text/plain")}, "file_type_not_allowed"),
        ({"file": ("loans.csv.exe", b"a,b\n1,2\n", "text/csv")}, "file_type_not_allowed"),
        ({"file": ("loans.csv", b"", "text/csv")}, "file_empty"),
        ([("file", ("a.csv", b"x,y\n", "text/csv")), ("file", ("b.csv", b"x,y\n", "text/csv"))],
         "file_required"),
        ({}, "file_required"),
    ],
    ids=["unknown part", "wrong extension", "double extension", "empty", "two files", "no part"],
)
def test_a_multipart_body_without_exactly_one_csv_or_xlsx_file_part_is_422(stack, files, code):
    r = stack.client.post(
        "/api/imports", files=files or None, data={} if not files else None,
        headers=stack.auth(),
    ) if files else stack.client.post(
        "/api/imports",
        content=b"--bnd--\r\n",
        headers={**stack.auth(), "Content-Type": "multipart/form-data; boundary=bnd"},
    )

    assert r.status_code == 422, r.text
    assert r.json()["errors"] == [{"loc": ["body", "file"], "code": code}]
    assert len(store(stack)) == 0


def test_a_broken_multipart_body_is_422_and_says_nothing_of_it(stack):
    body = b"--bnd\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.csv\"\r\n\r\n" \
           + CANARY.encode() + b"\r\n"  # never closed
    r = stack.client.post(
        "/api/imports",
        content=body,
        headers={**stack.auth(), "Content-Type": "multipart/form-data; boundary=bnd"},
    )

    assert r.status_code == 422 and CANARY not in r.text
    assert len(store(stack)) == 0


def test_the_name_the_client_gives_the_file_is_never_kept_or_echoed(stack):
    r = upload(stack, csv_file(row()), name=f"{NAME}-{GROUP}.csv")

    assert r.status_code == 201 and NAME not in r.text and GROUP not in r.text
    kept = next(iter(store(stack)._items.values()))
    assert kept.source.file_name == "import.csv"


# ---- upload: the limits ----------------------------------------------------------------------


def test_a_file_over_5_mib_is_413_and_a_file_just_under_it_is_read(stack):
    big = b"x" * (5 * 1024 * 1024 + 1)
    r = upload(stack, big)
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"

    wide = "z" * 190
    rows = [row(name=f"n{i}{wide}", group=wide, depositor=wide, depositor_group=wide)
            for i in range(6200)]
    data = csv_file(*rows)
    assert 4.5 * 1024 * 1024 < len(data) < 5 * 1024 * 1024
    ok = upload(stack, data)
    assert ok.status_code == 201, ok.text[:300]


def test_a_streamed_body_over_the_cap_is_413_too(stack):
    def chunks():
        yield b"--bnd\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.csv\"\r\n\r\n"
        for _ in range(6):
            yield b"a" * (1024 * 1024)

    r = stack.client.post(
        "/api/imports",
        content=chunks(),
        headers={**stack.auth(), "Content-Type": "multipart/form-data; boundary=bnd"},
    )

    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"


def test_a_file_with_too_many_rows_is_422_file_too_many_rows(stack, monkeypatch):
    monkeypatch.setattr(import_store_module, "MAX_ROWS", 3)

    r = upload(stack, csv_file(*[row(name=f"n{i}") for i in range(4)]))

    assert r.status_code == 422
    assert r.json()["errors"] == [{"loc": ["body", "file"], "code": "file_too_many_rows"}]


def test_a_spreadsheet_that_unpacks_to_far_more_than_it_weighs_is_refused_unread(stack):
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"\0" * (45 * 1024 * 1024))
    assert len(bomb.getvalue()) < 100_000

    r = upload(stack, bomb.getvalue(), name="loans.xlsx")

    assert r.status_code == 422
    assert r.json()["errors"] == [{"loc": ["body", "file"], "code": "file_too_large"}]


def test_a_sixth_waiting_preview_for_one_person_is_429_and_a_deleted_one_frees_a_place(stack):
    ids = [preview(stack, row(name=f"n{i}"))["import_id"] for i in range(5)]

    r = upload(stack, csv_file(row()))

    assert r.status_code == 429 and r.json()["code"] == "too_many_previews"
    assert stack.client.delete(f"/api/imports/{ids[0]}", headers=stack.auth()).status_code == 204
    assert upload(stack, csv_file(row())).status_code == 201


def test_a_full_store_refuses_a_second_person_too(stack, monkeypatch):
    monkeypatch.setattr(import_store_module, "MAX_PREVIEWS", 2)
    preview(stack, row())
    preview(stack, row(name="other"), role=Role.BOOKKEEPER)

    r = upload(stack, csv_file(row()), role=Role.BOOKKEEPER)

    assert r.status_code == 429


# ---- the preview lives in memory only ---------------------------------------------------------


def _forbid_temp_files(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a temporary file was opened")

    for name in ("SpooledTemporaryFile", "TemporaryFile", "NamedTemporaryFile", "mkstemp",
                 "mkdtemp", "TemporaryDirectory"):
        monkeypatch.setattr(tempfile, name, refuse)


def test_an_upload_over_1_mib_is_never_spooled_to_a_temporary_file(stack, monkeypatch):
    """The framework's UploadFile writes a part over 1 MiB to disk; this route must not."""
    headers = stack.auth()  # signing in writes the key file once: before the guard goes up
    _forbid_temp_files(monkeypatch)
    data = csv_file(*[row(name=f"n{i}", group="g" * 150) for i in range(8000)])
    assert len(data) > 1024 * 1024

    r = upload(stack, data, headers=headers)

    assert r.status_code == 201, r.text[:300]
    assert r.json()["preview"]["total_new"] == 8000


def test_an_xlsx_upload_and_its_commit_open_no_temporary_file(stack, monkeypatch):
    headers = stack.auth()
    _forbid_temp_files(monkeypatch)
    made = upload(stack, xlsx_file(row(), row(ref=A)), name="x.xlsx", headers=headers).json()

    assert commit(stack, made["import_id"], headers=headers).status_code == 202


def test_no_file_under_the_data_folder_holds_the_uploaded_text(stack):
    marker = "uniquemarkerzx"
    made = preview(stack, row(name=f"{marker} one"), row(ref=A, name=f"{marker} two"))
    commit(stack, made["import_id"])
    stack.container.shutdown()  # checkpoint the write-ahead log

    needle = marker.encode()
    for path in config.DB_PATH.parent.rglob("*"):
        if path.is_file():
            assert needle not in path.read_bytes(), path.name


# ---- the preview expires, is single-use, is the person's own ----------------------------------


class _Ticker:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def ticker(stack):
    ticker = _Ticker()
    stack.app.state.import_store = ImportStore(now=ticker)
    return ticker


def test_a_preview_expires_after_30_minutes(stack, ticker):
    made = preview(stack, row())["import_id"]
    ticker.now += 30 * 60 - 1
    assert len(store(stack)) == 1

    ticker.now += 2
    r = commit(stack, made)

    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert len(store(stack)) == 0 and counter(stack) == 5 and len(refs(stack)) == 5


def test_a_preview_just_inside_its_lifetime_still_commits(stack, ticker):
    made = preview(stack, row())["import_id"]
    ticker.now += 30 * 60 - 1

    assert commit(stack, made).status_code == 200


def test_an_expired_preview_makes_room_and_cannot_be_deleted(stack, ticker):
    made = preview(stack, row())["import_id"]
    ticker.now += 30 * 60 + 1

    assert stack.client.delete(f"/api/imports/{made}", headers=stack.auth()).status_code == 404


def test_commit_of_an_unknown_or_malformed_id_is_404_or_422_and_changes_nothing(stack):
    before = ledger(stack)

    assert commit(stack, "n" * 30).status_code == 404
    assert commit(stack, "short").status_code == 422  # not a shape an id has
    assert commit(stack, "x" * 80).status_code == 422
    assert ledger(stack) == before


def test_a_preview_commits_once(stack):
    made = preview(stack, row())["import_id"]

    first, second = commit(stack, made), commit(stack, made)

    assert (first.status_code, second.status_code) == (200, 404)
    assert len(refs(stack)) == 6


def test_a_preview_can_be_thrown_away_once(stack):
    made = preview(stack, row())["import_id"]

    first = stack.client.delete(f"/api/imports/{made}", headers=stack.auth())
    second = stack.client.delete(f"/api/imports/{made}", headers=stack.auth())

    assert (first.status_code, second.status_code) == (204, 404)
    assert commit(stack, made).status_code == 404
    assert len(store(stack)) == 0 and len(refs(stack)) == 5


def test_nobody_else_can_commit_or_delete_a_preview_not_even_the_owner(stack):
    made = preview(stack, row(ref=A), role=Role.BOOKKEEPER)["import_id"]

    assert commit(stack, made, Role.OWNER).status_code == 404
    assert stack.client.delete(f"/api/imports/{made}", headers=stack.auth()).status_code == 404
    assert len(store(stack)) == 1  # still the bookkeeper's
    assert commit(stack, made, Role.BOOKKEEPER).status_code == 202


# ---- commit: new rows at once ----------------------------------------------------------------


def test_commit_adds_new_rows_at_once_and_says_how_many(stack):
    made = preview(stack, row(), row(name="second one", amount="9000"))

    r = commit(stack, made["import_id"])

    assert r.status_code == 200
    assert r.json() == {
        "inserted": 2, "queued": 0, "skipped": 0, "skipped_items": [], "skipped_truncated": False,
    }
    assert len(refs(stack)) == 7 and not pending_reports(stack)
    names = {r[2] for r in ledger(stack)}
    assert {"priya nair", "second one"} <= names


def test_commit_mints_ids_for_rows_without_one_and_keeps_the_ones_the_file_names(stack):
    made = preview(stack, row(ref="2026_05_020"), row(name="minted"))

    commit(stack, made["import_id"])

    assert "2026_05_020" in refs(stack)
    assert "2026_05_021" in refs(stack)  # the counter moved to 20, so the next id follows it
    assert counter(stack) == 21


def test_commit_skips_a_bad_row_and_says_which_without_its_text(stack):
    made = preview(stack, row(), row(amount=f"{CANARY}", name=f"{NAME}"))

    r = commit(stack, made["import_id"])

    assert r.status_code == 200
    body = r.json()
    assert body["inserted"] == 1 and body["skipped"] == 1
    assert body["skipped_items"] == [{"code": "amount_not_number", "line": 3, "field": "amount"}]
    assert CANARY not in r.text and NAME not in r.text


def test_commit_is_one_transaction_a_row_that_cannot_be_saved_undoes_the_whole_import(
    stack, monkeypatch
):
    from loan_manager.infrastructure.repositories.sqlalchemy_loan_repo import (
        SqlAlchemyLoanRepository,
    )

    real = SqlAlchemyLoanRepository.add
    calls = []

    def flaky(self, loan):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError(f"disk exploded near {NAME} {AMOUNT}")
        return real(self, loan)

    monkeypatch.setattr(SqlAlchemyLoanRepository, "add", flaky)
    before = ledger(stack)
    made = preview(stack, row(), row(name="second"), row(name="third"))

    r = commit(stack, made["import_id"])

    assert r.status_code == 500 and r.json()["code"] == "import_failed"
    assert NAME not in r.text and str(AMOUNT) not in r.text and "RuntimeError" not in r.text
    assert ledger(stack) == before and counter(stack) == 5 and not pending_reports(stack)


def test_a_failed_approval_request_undoes_the_new_rows_too(stack, monkeypatch):
    from loan_manager.application.use_cases.reports.generate_report import GenerateReport

    def broken(self, uow, dto, attempt=0):
        raise RuntimeError("report store broke")

    monkeypatch.setattr(GenerateReport, "stage", broken)
    before = ledger(stack)
    made = preview(stack, row(), row(ref=A, name="changed"))

    r = commit(stack, made["import_id"])

    assert r.status_code == 500 and r.json()["code"] == "import_failed"
    assert ledger(stack) == before and counter(stack) == 5 and not pending_reports(stack)


# ---- commit: a replacement waits for the owner ------------------------------------------------


def test_a_row_that_replaces_a_loan_does_not_change_it_and_waits_in_one_replace_report(stack):
    before = ledger(stack)
    made = preview(
        stack,
        row(ref=A, name=NAME, amount=str(AMOUNT), group=GROUP),
        row(ref=D, name="zoya k", amount="1"),
        row(name="a new borrower"),
    )

    r = commit(stack, made["import_id"])

    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "pending" and body["inserted"] == 1 and body["queued"] == 2
    assert r.headers["location"] == f"/api/approvals/{body['report_id']}"
    # the replaced loans are untouched; only the new row was added
    assert [row_ for row_ in ledger(stack) if row_[0] in (A, D)] == [
        row_ for row_ in before if row_[0] in (A, D)
    ]
    assert len(refs(stack)) == 6
    (report,) = pending_reports(stack)
    assert str(report.report_id) == body["report_id"]
    assert report.report_mode == CalculationMode.REPLACE
    assert [rec.reference_id for rec in report.records] == [A, D]
    first = report.records[0]
    assert (first.borrower_name, first.borrower_group, first.amount) == (NAME, GROUP, AMOUNT)
    assert first.giving_date == date(2026, 5, 10) and first.due_date == date(2026, 11, 10)


def test_a_commit_with_only_replacements_adds_nothing_and_is_202(stack):
    made = preview(stack, row(ref=A, name="changed"))

    r = commit(stack, made["import_id"])

    assert r.status_code == 202 and r.json()["inserted"] == 0 and r.json()["queued"] == 1
    assert len(refs(stack)) == 5


def test_approving_a_replace_report_overwrites_the_loans_and_works_out_their_status(stack):
    made = preview(
        stack,
        row(ref=A, name="new name", amount="123", giving="2026-04-01", due="2026-04-30"),
        row(ref=C, name="third", due="", giving="2026-06-01"),
    )
    report_id = commit(stack, made["import_id"]).json()["report_id"]

    result = approver(stack).execute(report_id)

    assert result.success is True
    a = loan_row(stack, A)
    assert (a[2], a[3], a[6], a[7], a[8]) == (
        "new name", "nair fund", 123, date(2026, 4, 1), date(2026, 4, 30),
    )
    assert a[9] == "Overdue" and a[10] is True  # the due date passed: the status follows
    c = loan_row(stack, C)
    assert c[8] is None and c[9] == "Pending"  # a giving date in the future
    with stack.container.get_uow() as uow:
        assert uow.reports.get_by_report_id(report_id).status == ReportStatus.APPROVED
    assert counter(stack) == 5


def test_a_replace_report_cannot_be_undone(stack):
    made = preview(stack, row(ref=A, name="new name"))
    report_id = commit(stack, made["import_id"]).json()["report_id"]
    approver(stack).execute(report_id)

    undone = UndoApprovedReport(
        stack.container.get_uow, EventBus(), clock=stack.container.clock
    ).execute(report_id)

    assert undone.success is False and undone.reason == "unrecognized_report_mode"
    assert loan_row(stack, A)[2] == "new name"


def test_approving_a_replace_report_warns_when_the_loan_was_deleted_and_never_brings_it_back(stack):
    made = preview(stack, row(ref=A, name="new name"), row(ref=D, name="other"))
    report_id = commit(stack, made["import_id"]).json()["report_id"]
    stack.client.delete(f"/api/loans/{A}", headers={**stack.auth(), "If-Match": '"v1"'})

    warned = approver(stack).execute(report_id)

    assert warned.success is False and warned.requires_confirmation is True
    assert warned.deleted_ref_ids == [A]
    forced = approver(stack).execute(report_id, force=True)
    assert forced.success is True
    assert A not in refs(stack)  # a deleted id does not come back (Q51)
    assert loan_row(stack, D)[2] == "other"


def test_approving_a_replace_report_refuses_a_loan_archived_since_force_or_not(stack):
    made = preview(stack, row(ref=A, name="new name"), row(ref=D, name="other"))
    report_id = commit(stack, made["import_id"]).json()["report_id"]
    with stack.container.get_uow() as uow:
        uow.loans.set_inactive(A)
        uow.commit()

    for force in (False, True):
        result = approver(stack).execute(report_id, force=force)
        assert result.success is False and result.inactive_ref_ids == [A]
    assert loan_row(stack, D)[2] == "zoya khan" and loan_row(stack, A)[2] == "ravi kumar"


def test_the_replace_report_is_in_the_approval_queue_for_the_owner(stack):
    made = preview(stack, row(ref=A, name="new name"))
    report_id = commit(stack, made["import_id"]).json()["report_id"]

    listed = stack.client.get("/api/approvals", headers=stack.auth())
    detail = stack.client.get(f"/api/approvals/{report_id}", headers=stack.auth())

    assert listed.status_code == 200 and detail.status_code == 200
    assert report_id in [i["report_id"] for i in listed.json()["items"]]
    assert detail.json()["mode"] == "Replace"
    # the bookkeeper who imported it cannot approve it
    approve = stack.client.post(
        f"/api/approvals/{report_id}/approve",
        headers={**stack.auth(Role.BOOKKEEPER), "If-Match": '"v1"'},
        json={},
    )
    assert approve.status_code == 403


def approve_over_http(stack, report_id, **body):
    seen = stack.client.get(f"/api/approvals/{report_id}", headers=stack.auth())
    return stack.client.post(
        f"/api/approvals/{report_id}/approve",
        headers={**stack.auth(), "If-Match": seen.headers["etag"]},
        json=body,
    )


def test_the_owner_approves_a_replace_report_over_http_and_the_loan_changes(stack):
    made = preview(stack, row(ref=A, name="new name", amount="123"))
    report_id = commit(stack, made["import_id"]).json()["report_id"]

    r = approve_over_http(stack, report_id)

    assert r.status_code == 200, r.text
    assert loan_row(stack, A)[2] == "new name" and loan_row(stack, A)[6] == 123
    assert not pending_reports(stack)


def test_the_owner_cannot_approve_a_replace_report_for_a_loan_archived_since(stack):
    made = preview(stack, row(ref=A, name="new name"))
    report_id = commit(stack, made["import_id"]).json()["report_id"]
    with stack.container.get_uow() as uow:
        uow.loans.set_inactive(A)
        uow.commit()

    for body in ({}, {"force": True}):
        r = approve_over_http(stack, report_id, **body)
        assert r.status_code == 409 and r.json()["code"] == "loans_not_active"
    assert loan_row(stack, A)[2] == "ravi kumar" and len(pending_reports(stack)) == 1


# ---- Q51: a deleted loan's id is not issued again ---------------------------------------------


def delete_loan(stack, ref):
    DeleteLoan(stack.container.get_uow).execute(ref, allow_pending=True)


def test_a_row_naming_a_deleted_loans_id_is_flagged_in_the_preview_and_skipped_at_commit(stack):
    delete_loan(stack, D)
    delete_loan(stack, C)

    r = upload(stack, csv_file(row(ref=D, name=f"{CANARY}x"), row(), row(ref=C, name="y")))

    p = r.json()["preview"]
    assert p["total_invalid"] == 2 and p["total_new"] == 1
    assert p["problems"] == [
        {"code": "reference_id_retired", "line": 2, "field": "reference_id"},
        {"code": "reference_id_retired", "line": 4, "field": "reference_id"},
    ]
    assert CANARY not in r.text
    done = commit(stack, r.json()["import_id"])
    assert done.status_code == 200 and done.json()["inserted"] == 1 and done.json()["skipped"] == 2
    assert D not in refs(stack) and C not in refs(stack)
    assert done.json()["skipped_items"][0]["code"] == "reference_id_retired"


def test_the_highest_id_ever_issued_is_refused_once_its_loan_is_deleted(stack):
    """The counter stands at 5 and E (005) is the loan that took it: the id EQUAL to the counter
    is as used as any below it."""
    delete_loan(stack, ARCHIVED)
    assert counter(stack) == 5

    r = upload(stack, csv_file(row(ref=ARCHIVED), row(ref="2026_05_006")))

    p = r.json()["preview"]
    assert p["problems"] == [{"code": "reference_id_retired", "line": 2, "field": "reference_id"}]
    assert (p["total_new"], p["total_invalid"]) == (1, 1)


def test_an_id_above_the_counter_is_a_new_loan_and_one_below_it_that_never_existed_is_refused(
    stack,
):
    r = upload(
        stack, csv_file(row(ref="2026_05_006"), row(ref="2026_04_007"), row(ref="2026_05_003"))
    )

    p = r.json()["preview"]
    # 006 is free (the counter stands at 5); a month with no counter is free; 003 names a loan
    assert (p["total_new"], p["total_replace"], p["total_invalid"]) == (2, 1, 0)


def test_the_rule_reads_the_counter_as_it_was_before_the_import_so_file_order_is_irrelevant(stack):
    made = preview(stack, row(ref="2026_05_010"), row(ref="2026_05_007"), row(ref="2026_05_006"))
    assert made["preview"]["total_invalid"] == 0

    r = commit(stack, made["import_id"])

    assert r.status_code == 200 and r.json()["inserted"] == 3 and r.json()["skipped"] == 0
    assert counter(stack) == 10


def test_a_loan_deleted_between_the_preview_and_the_commit_is_not_brought_back(stack):
    made = preview(stack, row(ref=A, name="new name"), row(name="fresh"))
    stack.client.delete(f"/api/loans/{A}", headers={**stack.auth(), "If-Match": '"v1"'})

    r = commit(stack, made["import_id"])

    assert r.status_code == 200
    assert r.json()["inserted"] == 1 and r.json()["skipped"] == 1
    assert r.json()["skipped_items"][0]["code"] == "reference_id_retired"
    assert A not in refs(stack) and not pending_reports(stack)


def test_the_desktops_import_still_brings_a_deleted_id_back(stack):
    """Q51 is for the API: the desktop's import behaves as it always did."""
    delete_loan(stack, D)
    source = SpreadsheetSource("loans.csv", csv_file(row(ref=D, name="back again")))
    importer = stack.container.get_import_loans()

    shown = importer.preview(source)
    done = importer.commit(source, approved_overwrites=shown.overwrite_ids)

    assert (shown.total_new, shown.total_invalid) == (1, 0)
    assert (done.inserted, done.updated, done.skipped, done.queued) == (1, 0, 0, 0)
    assert loan_row(stack, D)[2] == "back again"


# ---- Q50: an archived loan is not replaced ----------------------------------------------------


def test_a_row_naming_an_archived_loan_is_flagged_and_skipped_and_the_loan_stays_as_it_was(stack):
    before = loan_row(stack, ARCHIVED)

    r = upload(stack, csv_file(row(ref=ARCHIVED, name=f"{CANARY}z"), row(ref=A, name="ok")))

    p = r.json()["preview"]
    assert p["problems"] == [{"code": "loan_not_active", "line": 2, "field": "reference_id"}]
    assert (p["total_invalid"], p["total_replace"]) == (1, 1) and CANARY not in r.text
    done = commit(stack, r.json()["import_id"])
    assert done.status_code == 202 and done.json()["queued"] == 1 and done.json()["skipped"] == 1
    assert loan_row(stack, ARCHIVED) == before
    (report,) = pending_reports(stack)
    assert [rec.reference_id for rec in report.records] == [A]


def test_the_desktops_import_still_replaces_an_archived_loan(stack):
    source = SpreadsheetSource("loans.csv", csv_file(row(ref=ARCHIVED, name="revived")))
    importer = stack.container.get_import_loans()

    shown = importer.preview(source)
    done = importer.commit(source, approved_overwrites=shown.overwrite_ids)

    assert shown.total_overwrite == 1 and shown.total_invalid == 0
    assert (done.updated, done.queued, done.report_id) == (1, 0, None)
    assert loan_row(stack, ARCHIVED)[2] == "revived"


# ---- the book changes between the preview and the commit --------------------------------------


def test_a_loan_created_under_a_new_rows_id_after_the_preview_is_409_and_nothing_is_written(stack):
    made = preview(stack, row(ref="2026_05_006", name="mine"), row(name="other new"))
    with stack.container.get_uow() as uow:  # someone else took 006 in the meantime
        uow.loans.add(_loan(("2026_05_006", "theirs", "g", "d", None, 1, date(2026, 5, 1), None)))
        uow.commit()
    before = ledger(stack)

    r = commit(stack, made["import_id"])

    assert r.status_code == 409 and r.json()["code"] == "ledger_changed"
    assert ledger(stack) == before and not pending_reports(stack)
    assert len(store(stack)) == 0  # a stale preview is spent: preview the file again


def test_a_loan_that_vanished_without_a_counter_hold_is_409_and_is_not_made_again(stack):
    """An id above the counter (an old import left it lagging) names a loan; the preview calls it
    a replacement. The loan is removed behind the counter's back, so Q51's counter check cannot see
    it: the commit still refuses, as a changed book, and creates nothing."""
    with stack.container.get_uow() as uow:
        uow.loans.add(_loan(("2026_05_050", "ghost", "g", "d", None, 1, date(2026, 5, 1), None)))
        uow.commit()
    made = preview(stack, row(ref="2026_05_050", name="back"), row(name="fresh"))
    assert made["preview"]["total_replace"] == 1
    with stack.container.get_uow() as uow:
        uow.loans.delete("2026_05_050")  # no hold: the counter stays below 50
        uow.commit()
    before = ledger(stack)

    r = commit(stack, made["import_id"])

    assert r.status_code == 409 and r.json()["code"] == "ledger_changed"
    assert ledger(stack) == before and "2026_05_050" not in refs(stack)


# ---- values no loan could hold ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad", "field"),
    [
        (row(name="n" * 201), "borrower_name"),
        (row(group="g" * 201), "borrower_group"),
        (row(depositor="d" * 201), "depositor_name"),
        (row(depositor_group="d" * 201), "depositor_group"),
        (row(amount=str(10**12 + 1)), "amount"),
        (row(giving="1899-12-31"), "giving_date"),
        (row(due="2201-01-01"), "due_date"),
        (row(ref="2026_13_001"), "reference_id"),
        (row(ref="2026_05_1000000000"), "reference_id"),
        (row(ref="1800_05_001"), "reference_id"),
    ],
)
def test_a_value_no_loan_could_hold_is_a_row_problem_with_its_field(stack, bad, field):
    r = upload(stack, csv_file(bad, row()))

    assert r.status_code == 201
    p = r.json()["preview"]
    assert p["problems"] == [{"code": "value_out_of_range", "line": 2, "field": field}]
    assert (p["total_new"], p["total_invalid"]) == (1, 1)
    done = commit(stack, r.json()["import_id"])
    assert done.json()["inserted"] == 1 and done.json()["skipped"] == 1


def test_values_at_the_limits_are_accepted(stack):
    r = upload(stack, csv_file(
        row(name="n" * 200, amount=str(10**12), giving="1900-01-01", due="2200-12-31",
            ref="2026_05_999999999"),
    ))

    assert r.json()["preview"]["total_invalid"] == 0


# ---- the raw scan: log, error bodies, preview and ledger file ---------------------------------


def run_every_import_route_with_secrets(stack) -> list[str]:
    """Every route and every refusal, with cell text, names, groups and amounts in the file.
    Returns each response body, for the scan."""
    h = stack.auth()
    bodies = []

    def keep(r):
        bodies.append(r.text)
        return r

    bad_rows = [
        row(name=NAME, group=GROUP, amount=str(AMOUNT), depositor=f"{NAME}{CANARY}"),
        row(name=NAME, amount=f"{AMOUNT}.5"),  # paise
        row(name=NAME, giving=f"{CANARY}-{AMOUNT}"),  # not a date
        row(name="", group=GROUP, amount=str(AMOUNT)),
        row(name=NAME, ref=f"{CANARY}-{GROUP}"),  # legacy id (a note)
        row(ref=D, name=NAME, group=GROUP, amount=str(AMOUNT)),  # replaces D
        row(ref=ARCHIVED, name=NAME, amount=str(AMOUNT)),  # archived
        row(name=NAME, amount=str(10**13)),  # out of range
    ]
    delete_loan(stack, B)
    bad_rows.append(row(ref=B, name=NAME, amount=str(AMOUNT)))  # a deleted id
    made = keep(stack.client.post(
        "/api/imports", headers=h,
        files={"file": (f"{NAME}.csv", csv_file(*bad_rows, header=[*HEADER[:-1], f"{CANARY}ref"]),
                        "text/csv")},
    ))
    spare = keep(stack.client.post(
        "/api/imports", headers=h,
        files={"file": (f"{GROUP}.csv", csv_file(row(name=NAME)), "text/csv")},
    )).json()["import_id"]
    keep(stack.client.delete(f"/api/imports/{spare}", headers=h))
    keep(stack.client.delete(f"/api/imports/{spare}", headers=h))  # 404
    keep(stack.client.post(f"/api/imports/{spare}/commit", headers=h))  # 404
    keep(stack.client.post("/api/imports", headers=h, content=NAME.encode()))  # 415
    keep(stack.client.post(
        "/api/imports", headers=h, files={"file": (f"{NAME}.txt", NAME.encode(), "text/plain")}
    ))
    keep(stack.client.post(
        "/api/imports", headers=h,
        files={"file": ("a.csv", f"{NAME}x,{CANARY}y\n{AMOUNT},1\n".encode(), "text/csv")},
    ))  # header refused
    keep(stack.client.post(
        "/api/imports", headers=h, files={"file": ("a.xlsx", NAME.encode(), "text/plain")}
    ))  # unreadable
    keep(stack.client.post(
        "/api/imports", headers=stack.auth(Role.VIEWER),
        files={"file": ("a.csv", csv_file(row(name=NAME)), "text/csv")},
    ))
    keep(commit(stack, made.json()["import_id"]))
    bodies.append(made.text)
    return bodies


def test_the_server_log_holds_no_name_group_amount_or_cell_text_from_any_import_route(
    stack, caplog
):
    with caplog.at_level(logging.DEBUG):
        run_every_import_route_with_secrets(stack)
    text = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records).lower()

    assert text  # the routes did log: the scan is not looking at nothing
    for banned in (NAME, GROUP, str(AMOUNT), str(10**13), CANARY):
        assert banned not in text


def test_no_response_of_any_import_route_holds_a_name_group_amount_or_cell_text(stack):
    bodies = run_every_import_route_with_secrets(stack)

    assert len(bodies) >= 12
    for body in bodies:
        lowered = body.lower()
        for banned in (NAME, GROUP, str(AMOUNT), str(10**13), CANARY, "legacy"):
            assert banned not in lowered, banned


def test_an_unhandled_failure_inside_an_import_route_leaks_nothing(stack, monkeypatch, caplog):
    from loan_manager.application.use_cases.data import import_loans

    def explode(self, source):
        raise RuntimeError(f"{NAME} owes {AMOUNT} in {GROUP}")

    monkeypatch.setattr(import_loans.ImportLoans, "preview", explode)

    with caplog.at_level(logging.DEBUG):
        r = upload(stack, csv_file(row(name=NAME)))

    assert r.status_code == 500 and r.json()["detail"] == "RuntimeError"
    text = r.text + "\n".join(f"{x.getMessage()} {x.exc_text or ''}" for x in caplog.records)
    for banned in (NAME, GROUP, str(AMOUNT)):
        assert banned not in text


def test_no_import_leaves_a_name_group_or_amount_in_clear_in_the_ledger_file(stack):
    run_every_import_route_with_secrets(stack)
    made = preview(stack, row(name=NAME, group=GROUP, amount=str(AMOUNT + 1)))
    commit(stack, made["import_id"])
    stack.container.shutdown()  # checkpoint the write-ahead log into the file

    raw = b"".join(
        p.read_bytes()
        for p in (config.DB_PATH, config.DB_PATH.with_name(config.DB_PATH.name + "-wal"))
        if p.exists()
    )
    assert len(raw) > 0
    for banned in (NAME, GROUP, str(AMOUNT), str(AMOUNT + 1)):
        assert banned.encode() not in raw


def test_the_stored_preview_is_gone_from_memory_after_commit_and_after_delete(stack):
    a = preview(stack, row())["import_id"]
    b = preview(stack, row(name="b"))["import_id"]
    commit(stack, a)
    stack.client.delete(f"/api/imports/{b}", headers=stack.auth())

    assert len(store(stack)) == 0 and not store(stack)._items


# ---- the write lock: an import commit racing a create or a delete -----------------------------


def race(stack, calls):
    """Run each `call(client, headers)` in its own thread, released together: [(status, code)]."""
    barrier = threading.Barrier(len(calls))
    out: list[tuple[int, str | None]] = []
    lock = threading.Lock()

    def worker(call) -> None:
        client = TestClient(stack.app, raise_server_exceptions=False)
        headers = stack.auth()
        barrier.wait()
        r = call(client, headers)
        with lock:
            out.append((r.status_code, r.json().get("code") if r.content else None))

    threads = [threading.Thread(target=worker, args=(c,)) for c in calls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return out


def _pause_after(monkeypatch, owner, name, thread_name, reached, release, wait=10):
    """Hold the thread called `thread_name` right after its first call to `owner.name`."""
    real = getattr(owner, name)

    def wrapper(self, *args, **kwargs):
        out = real(self, *args, **kwargs)
        if threading.current_thread().name == thread_name and not reached.is_set():
            reached.set()
            release.wait(wait)
        return out

    monkeypatch.setattr(owner, name, wrapper)


def test_an_import_commit_racing_a_delete_never_mints_the_deleted_id(stack, monkeypatch):
    """R4.1, real threads. The ledger's counter lags (an old import left it empty) and A to D
    exist. An import commit has read the counter to mint an id; a DELETE of D then runs; the
    commit goes on. With the write lock the delete waits for the commit (or the commit finishes
    first): either way D is never handed out again, by this import or by the next create."""
    from loan_manager.infrastructure.repositories import sqlalchemy_meta_repo

    with stack.container.get_uow() as uow:
        uow.loans.delete(ARCHIVED)
        uow.loan_meta.set_last_order("2026_05", 0)  # the counter lags the loans
        uow.commit()
    made = preview(stack, row(name="minted by the import"))
    reached, release = threading.Event(), threading.Event()
    _pause_after(
        monkeypatch, sqlalchemy_meta_repo.SqlAlchemyLoanMetaRepository, "get_last_order",
        "importer", reached, release, wait=3,
    )
    result: list = []
    importer = threading.Thread(
        target=lambda: result.append(
            stack.container.get_import_loans().commit(
                SpreadsheetSource("loans.csv", csv_file(row(name="minted by the import")))
            )
        ),
        name="importer",
    )
    deleter = threading.Thread(
        target=lambda: DeleteLoan(stack.container.get_uow).execute(D, 1, allow_pending=True),
        name="deleter",
    )
    importer.start()
    assert reached.wait(10)
    deleter.start()
    deleter.join(0.5)  # unlocked, the delete is done by now; locked, it waits for the commit
    release.set()
    importer.join(30)
    deleter.join(30)

    assert result and result[0].inserted == 1
    assert D not in refs(stack)
    follow_up = CreateLoan(
        stack.container.get_uow, ReferenceIdService(), stack.container.event_bus,
        stack.container.clock,
    ).execute(LoanCreateDTO(
        borrower_name="next", borrower_group="g", depositor_name="d", amount=1,
        giving_date=date(2026, 5, 10), due_period=6,
    ))
    assert follow_up.reference_id != D
    assert made["import_id"]


def test_import_commits_racing_creates_never_give_a_500_or_two_loans_one_id(stack):
    for round_ in range(4):
        made = [
            preview(stack, row(name=f"imp {round_} {i}", ref=f"2026_05_{100 + round_ * 10 + i}"),
                    row(name=f"imp minted {round_} {i}"))["import_id"]
            for i in range(2)
        ]
        calls = [
            lambda c, h, i=i: c.post(f"/api/imports/{i}/commit", headers=h) for i in made
        ] + [
            lambda c, h: c.post("/api/loans", headers=h, json={
                "borrower_name": "racer", "borrower_group": "g", "depositor_name": "d",
                "amount": 1, "giving_date": "2026-05-10", "due_period": 6,
            })
            for _ in range(2)
        ]

        out = race(stack, calls)

        assert [code for code, _ in out if code >= 500] == [], out
        assert {code for code, _ in out} <= {200, 201, 409}, out
        all_refs = refs(stack)
        assert len(all_refs) == len(set(all_refs))


def test_an_import_commit_racing_a_delete_of_the_loan_it_replaces_is_never_a_500(stack):
    for ref in (A, B, C, D):
        made = preview(stack, row(ref=ref, name="replacement"))["import_id"]
        out = race(stack, [
            lambda c, h, made=made: c.post(f"/api/imports/{made}/commit", headers=h),
            lambda c, h, ref=ref: c.delete(f"/api/loans/{ref}", headers={**h, "If-Match": '"v1"'}),
        ])

        assert [code for code, _ in out if code >= 500] == [], out
        assert ref not in refs(stack) or loan_row(stack, ref)[2] != "replacement"


# ---- parity: the routes say what the use case says --------------------------------------------


def test_upload_over_http_counts_what_the_use_case_previews(stack):
    data = csv_file(
        row(), row(name="two"), row(ref=A), row(ref="2026_05_012"), row(amount="x"), row(name="")
    )
    rules_free = stack.container.get_import_loans()
    shown = rules_free.preview(SpreadsheetSource("loans.csv", data))

    p = upload(stack, data).json()["preview"]

    assert p["total_new"] == shown.total_new == 3
    assert p["total_replace"] == shown.total_overwrite == 1
    assert p["total_invalid"] == shown.total_invalid == 2
    assert p["replace_sample"] == shown.sample_overwrite_ids == [A]
    assert [(i["code"], i["line"], i["field"]) for i in p["problems"]] == [
        (m.code.value, m.line, m.field) for m in shown.problem_items
    ]


def test_commit_over_http_does_what_the_use_case_previewed(stack):
    data = csv_file(row(), row(name="two"), row(ref=A, name="changed"), row(amount="x"))
    shown = stack.container.get_import_loans().preview(SpreadsheetSource("loans.csv", data))
    made = upload(stack, data).json()

    r = commit(stack, made["import_id"])

    body = r.json()
    assert (body["inserted"], body["queued"], body["skipped"]) == (
        shown.total_new, shown.total_overwrite, shown.total_invalid,
    )
    assert {x[2] for x in ledger(stack)} >= {"priya nair", "two"}
    assert loan_row(stack, A)[2] == "ravi kumar"  # the replacement waits


def test_the_replace_report_is_announced_once_after_it_is_saved(stack):
    from loan_manager.domain.events.report_events import ReportGenerated

    heard: list[str] = []
    stack.container.event_bus.subscribe(
        ReportGenerated, lambda e: heard.append((e.report_id, len(pending_reports(stack))))
    )
    made = preview(stack, row(ref=A, name="x"), row(ref=D, name="y"))

    report_id = commit(stack, made["import_id"]).json()["report_id"]

    assert heard == [(report_id, 1)]  # once, and the report was already saved when it was heard


def test_a_commit_that_queues_replacements_needs_an_event_bus(stack):
    from loan_manager.application.use_cases.data.import_loans import (
        API_IMPORT_RULES,
        ImportLoans,
    )

    with pytest.raises(ValueError):
        ImportLoans(
            stack.container.get_uow, stack.container.get_spreadsheet_reader(),
            rules=API_IMPORT_RULES,
        )
