"""Wave 2b, lane R2: the report and approval read endpoints.

GET /api/reports, /api/reports/{id}/records, /api/approvals and /api/approvals/{id}, through the
real Container on a throwaway ledger. `reports` is the approval queue (Q2); the API status words
are pending, approved, rejected, reverted, and the stored "Declined" is `rejected` (Q3).
"""

from __future__ import annotations

import itertools
import json
import logging
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.api.models.reports import (
    ApiReportStatus,
    to_api_status,
    to_stored_status,
)
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.use_cases.reports.get_recent_approved_reports import (
    GetRecentlyApprovedReports,
)
from loan_manager.application.use_cases.reports.read_reports import GetReportById
from loan_manager.container import Container
from loan_manager.domain.entities.report import Report, ReportRecord
from loan_manager.domain.value_objects.report_id import ReportId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportStatus,
)
from loan_manager.infrastructure.database.session import DatabaseSession
from sqlalchemy import event

NAME = "zorbaxquill"  # a fake borrower name that appears nowhere else
DEPOSITOR = "wendelmarsh"
GROUP = "grpvermillion"
AMOUNT = 7654321
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
_SEQ = itertools.count(20260101)
SHARED = ["2026_05_900", "2026_05_900b"]  # seed() gives each report ref and ref+'b'
T0 = datetime(2026, 5, 1, 9, 0, 0)


# ---- status words (Q3) ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "api"),
    [
        (ReportStatus.PENDING, "pending"),
        (ReportStatus.APPROVED, "approved"),
        (ReportStatus.DECLINED, "rejected"),
        (ReportStatus.REVERTED, "reverted"),
    ],
)
def test_the_four_status_words_and_declined_is_rejected(stored, api):
    assert to_api_status(stored).value == api
    assert to_stored_status(ApiReportStatus(api)) is stored


def test_every_stored_status_has_an_api_word_and_back():
    assert {s.value for s in ApiReportStatus} == {"pending", "approved", "rejected", "reverted"}
    for stored in ReportStatus:
        assert to_stored_status(to_api_status(stored)) is stored


# ---- fixtures ------------------------------------------------------------------------


def _record(report_id: str, ref: str, rid: int | None = None) -> ReportRecord:
    return ReportRecord(
        id=rid,
        report_id=report_id,
        reference_id=ref,
        borrower_name=NAME,
        depositor_name=DEPOSITOR,
        depositor_group=GROUP,
        amount=AMOUNT,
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


def seed(container, n: int, status: ReportStatus, refs: list[str] | None = None) -> list[str]:
    """`n` reports in `status`, each with 2 records, one minute apart (newest last)."""
    ids = []
    with container.get_uow() as uow:
        for i in range(n):
            rid = f"RPT_{next(_SEQ):08d}_001"
            ref = (refs or [f"2026_05_{i + 1:03d}"])[0]
            when = T0 + timedelta(minutes=i)
            records = [_record(rid, ref), _record(rid, f"{ref}b")]
            uow.reports.save(
                Report(
                    id=None,
                    report_id=ReportId(rid),
                    report_mode=CalculationMode.MONTHLY,
                    status=status,
                    records=records,
                    created_at=when,
                    updated_at=when,
                    actor=ReportActor.FORM,
                )
            )
            ids.append(rid)
        uow.commit()
    return ids


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    provider = container.identity_provider()
    passwords = {}
    for role, email in EMAILS.items():
        passwords[role] = secrets.token_urlsafe(16)
        uid = provider.add_account(email, passwords[role])
        container.memberships().add(Membership(uid, "org-1", "Test Org", role, True))

    class Stack:
        pass

    s = Stack()
    s.container = container
    app = create_app(container, extra_routers=service_routers())
    s.client = TestClient(app, raise_server_exceptions=False)
    s.auth = lambda role: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


def _get(stack, url, role=Role.VIEWER, **kw):
    return stack.client.get(url, headers=stack.auth(role), **kw)


# ---- roles (Q19) ---------------------------------------------------------------------


@pytest.mark.parametrize("role", list(Role))
def test_every_role_reads_every_endpoint(stack, role):
    (rid,) = seed(stack.container, 1, ReportStatus.PENDING)
    for url in (
        "/api/reports",
        f"/api/reports/{rid}/records",
        "/api/approvals",
        f"/api/approvals/{rid}",
    ):
        assert _get(stack, url, role).status_code == 200, (role, url)


def test_no_token_is_401_on_every_endpoint(stack):
    (rid,) = seed(stack.container, 1, ReportStatus.PENDING)
    for url in (
        "/api/reports",
        f"/api/reports/{rid}/records",
        "/api/approvals",
        f"/api/approvals/{rid}",
    ):
        r = stack.client.get(url)
        assert r.status_code == 401 and r.json()["code"] == "invalid_token", url


# ---- statuses at the edge -------------------------------------------------------------


def test_declined_is_listed_and_filtered_as_rejected(stack):
    (rid,) = seed(stack.container, 1, ReportStatus.DECLINED)
    seed(stack.container, 1, ReportStatus.PENDING)
    body = _get(stack, "/api/reports", params={"status": "rejected"}).json()
    assert [(i["report_id"], i["status"]) for i in body["items"]] == [(rid, "rejected")]
    assert "Declined" not in _get(stack, f"/api/approvals/{rid}").text


@pytest.mark.parametrize("status", ["pending", "approved", "rejected", "reverted"])
def test_each_status_word_filters_its_own_reports(stack, status):
    for s in ReportStatus:
        seed(stack.container, 1, s)
    items = _get(stack, "/api/reports", params={"status": status}).json()["items"]
    assert [i["status"] for i in items] == [status]


@pytest.mark.parametrize("word", ["Declined", "declined", "Pending", "ALL"])
def test_a_stored_or_unknown_status_word_is_422(stack, word):
    r = _get(stack, "/api/reports", params={"status": word})
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"


# ---- parity with the use cases ---------------------------------------------------------


def test_approved_list_matches_get_recently_approved(stack):
    seed(stack.container, 3, ReportStatus.APPROVED)
    expected = GetRecentlyApprovedReports(stack.container.get_uow).execute(limit=10)
    items = _get(stack, "/api/reports", params={"status": "approved"}).json()["items"]
    assert [i["report_id"] for i in items] == [d.report_id for d in expected]
    assert [i["record_count"] for i in items] == [len(d.records) for d in expected]


def test_records_match_the_use_case_dto(stack):
    (rid,) = seed(stack.container, 1, ReportStatus.APPROVED)
    dto = GetReportById(stack.container.get_uow).execute(rid)
    body = _get(stack, f"/api/reports/{rid}/records").json()
    assert body["next_cursor"] is None
    assert body["items"] == [
        json.loads(r.model_dump_json()) for r in sorted(dto.records, key=lambda r: r.id)
    ]
    assert body["items"][0]["amount"] == AMOUNT


def test_approval_detail_carries_records_and_conflicts(stack):
    a = seed(stack.container, 1, ReportStatus.PENDING, refs=["2026_05_900"])[0]
    b = seed(stack.container, 1, ReportStatus.PENDING, refs=["2026_05_900"])[0]
    detail = _get(stack, f"/api/approvals/{a}").json()
    assert detail["status"] == "pending"
    assert detail["conflict_ref_ids"] == SHARED
    assert len(detail["records"]) == 2
    queue = _get(stack, "/api/approvals").json()["items"]
    assert {i["report_id"] for i in queue} == {a, b}
    assert all(i["conflict_ref_ids"] == SHARED for i in queue)
    assert "conflict_ref_ids" not in _get(stack, "/api/reports").json()["items"][0]


# ---- missing, malformed ----------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/reports/{}/records", "/api/approvals/{}"])
def test_unknown_report_is_404_without_echo(stack, path):
    r = _get(stack, path.format("RPT_20260101_999"))
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert "RPT_20260101_999" not in r.text


@pytest.mark.parametrize("path", ["/api/reports/{}/records", "/api/approvals/{}"])
def test_malformed_report_id_is_422(stack, path):
    assert _get(stack, path.format("not-a-report")).status_code == 422


def test_limit_is_bounded(stack):
    assert _get(stack, "/api/reports", params={"limit": 0}).status_code == 422
    assert _get(stack, "/api/approvals", params={"limit": 101}).status_code == 422


# ---- paging ----------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["/api/reports", "/api/approvals"])
def test_pages_walk_newest_first_without_gaps(stack, url):
    seed(stack.container, 5, ReportStatus.PENDING)
    seen, cursor = [], None
    for _ in range(5):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        body = _get(stack, url, params=params).json()
        seen += [i["report_id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 5 and len(set(seen)) == 5
    full = [i["report_id"] for i in _get(stack, url, params={"limit": 100}).json()["items"]]
    assert seen == full


def test_non_pending_pages_walk_too(stack):
    seed(stack.container, 5, ReportStatus.APPROVED)
    seen, cursor = [], None
    while True:
        params = {"status": "approved", "limit": 2, **({"cursor": cursor} if cursor else {})}
        body = _get(stack, "/api/reports", params=params).json()
        seen += [i["report_id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 5 and len(set(seen)) == 5


def test_a_cursor_replayed_with_another_status_or_route_is_refused(stack):
    seed(stack.container, 3, ReportStatus.PENDING)
    cursor = _get(stack, "/api/reports", params={"limit": 1}).json()["next_cursor"]
    for url, extra in (
        ("/api/reports", {"status": "approved"}),
        ("/api/approvals", {}),
    ):
        r = _get(stack, url, params={"cursor": cursor, **extra})
        assert r.status_code == 400 and r.json()["code"] == "invalid_cursor", url


def test_records_cursor_is_bound_to_its_report(stack):
    (a,) = seed(stack.container, 1, ReportStatus.PENDING)
    (b,) = seed(stack.container, 1, ReportStatus.APPROVED)
    first = _get(stack, f"/api/reports/{a}/records", params={"limit": 1}).json()
    assert len(first["items"]) == 1 and first["next_cursor"]
    params = {"limit": 1, "cursor": first["next_cursor"]}
    second = _get(stack, f"/api/reports/{a}/records", params=params).json()
    assert second["items"][0]["id"] != first["items"][0]["id"] and second["next_cursor"] is None
    r = _get(stack, f"/api/reports/{b}/records", params={"cursor": first["next_cursor"]})
    assert r.status_code == 400 and r.json()["code"] == "invalid_cursor"


# ---- query count (N+1) -------------------------------------------------------------------


def _count_report_queries(stack, url, **params):
    engine = DatabaseSession.get_engine()
    seen: list[str] = []

    def spy(conn, cursor, statement, *a):
        low = statement.lower()
        if "from reports" in low or "from report_records" in low:
            seen.append(statement)

    headers = stack.auth(Role.OWNER)  # sign in first: its own queries are not counted
    event.listen(engine, "before_cursor_execute", spy)
    try:
        r = stack.client.get(url, headers=headers, params=params)
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    assert r.status_code == 200
    return len(seen)


@pytest.mark.parametrize(
    ("url", "params", "status", "expected"),
    [
        ("/api/reports", {}, ReportStatus.PENDING, 1),
        ("/api/approvals", {}, ReportStatus.PENDING, 1),
        ("/api/reports", {"status": "approved"}, ReportStatus.APPROVED, 2),
        ("/api/approvals", {"status": "reverted"}, ReportStatus.REVERTED, 2),
        ("/api/reports", {"status": "rejected"}, ReportStatus.DECLINED, 2),
    ],
)
def test_list_query_count_is_fixed_whatever_the_page_size(stack, url, params, status, expected):
    seed(stack.container, 2, status)
    small = _count_report_queries(stack, url, **params)
    seed(stack.container, 8, status)
    assert _count_report_queries(stack, url, **params) == small == expected


# ---- NPI ---------------------------------------------------------------------------------


def test_lists_hold_no_name_group_or_amount_and_logs_stay_clean(stack, caplog):
    caplog.set_level(logging.DEBUG)
    seed(stack.container, 2, ReportStatus.PENDING)
    ids = []
    for url in ("/api/reports", "/api/approvals"):
        r = _get(stack, url)
        for secret in (NAME, DEPOSITOR, GROUP, str(AMOUNT)):
            assert secret not in r.text, url
        ids += [i["report_id"] for i in r.json()["items"]]
    _get(stack, f"/api/reports/{ids[0]}/records")
    _get(stack, f"/api/approvals/{ids[0]}")
    _get(stack, "/api/approvals/RPT_20260101_999")
    logged = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    for secret in (NAME, DEPOSITOR, GROUP, str(AMOUNT)):
        assert secret not in logged
