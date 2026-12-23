"""Wave 2b, lane R1: the security read endpoints, through the real Container.

Per endpoint (API_ENDPOINT_PLAN definition of done): OpenAPI snapshot (test_api_contract),
use-case and HTTP parity, each role, a raw log scan, an exact query count, fail-first proofs.
"""

from __future__ import annotations

import logging
import secrets
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.dtos.security_dto import SecurityFilterDTO
from loan_manager.application.dtos.security_read_dto import SecurityPageQueryDTO
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.use_cases.securities.get_security_page import GetSecurityPage
from loan_manager.container import Container
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.database.session import DatabaseSession
from sqlalchemy import event

EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
NOW = datetime(2026, 1, 1)

# (borrower, borrower group, depositor, depositor group, amount, giving, due, status)
ROWS = [
    (
        "ravi kumar",
        "sharma fund",
        "meera iyer",
        "iyer trust",
        123457,
        date(2026, 1, 5),
        date(2026, 5, 5),
        SecurityStatus.ACTIVE,
    ),
    (
        "sita rao",
        "sharma fund",
        "meera iyer",
        "iyer trust",
        223458,
        date(2026, 2, 7),
        date(2026, 6, 7),
        SecurityStatus.ACTIVE,
    ),
    (
        "anil das",
        "das circle",
        "john dsouza",
        None,
        323459,
        date(2026, 3, 9),
        None,
        SecurityStatus.PENDING,
    ),
    (
        "zoya khan",
        "das circle",
        "john dsouza",
        "dsouza set",
        423460,
        date(2025, 12, 1),
        date(2026, 2, 1),
        SecurityStatus.OVERDUE,
    ),
    (
        "omar sheikh",
        "khan clan",
        "meera iyer",
        "iyer trust",
        523461,
        date(2026, 4, 2),
        date(2026, 8, 2),
        SecurityStatus.ACTIVE,
    ),
]
NPI = [
    "ravi kumar",
    "sita rao",
    "anil das",
    "zoya khan",
    "omar sheikh",
    "sharma fund",
    "das circle",
    "khan clan",
    "meera iyer",
    "john dsouza",
    "iyer trust",
    "dsouza set",
    "123457",
    "223458",
    "323459",
    "423460",
    "523461",
]


def _security(i: int, row) -> Security:
    b, bg, d, dg, amount, giving, due, status = row
    return Security(
        id=None,
        reference_id=ReferenceId(f"2026_01_{i + 1:03d}"),
        borrower_name=b,
        borrower_group=bg,
        depositor_name=d,
        depositor_group=dg,
        amount=Money(amount),
        giving_date=giving,
        due_period=None,
        due_date=due,
        status=status,
        is_active=True,
        created_at=NOW,
        updated_at=NOW,
    )


def _seed(container, rows=ROWS, start=0) -> None:
    with container.get_uow() as uow:
        for i, row in enumerate(rows, start):
            uow.securities.add(_security(i, row))
        uow.commit()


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
    _seed(container)

    class Stack:
        pass

    s = Stack()
    s.container = container
    s.client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


def refs(page: dict) -> list[str]:
    return [x["reference_id"] for x in page["items"]]


# ---- roles ------------------------------------------------------------------------------

ENDPOINTS = [
    ("GET", "/api/securities", None),
    ("POST", "/api/securities/search", {}),
    ("GET", "/api/securities/2026_01_001", None),
    ("GET", "/api/securities/facets?field=status", None),
    ("GET", "/api/lookups/borrower_name", None),
]


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_every_role_reads(stack, role, method, path, body):
    r = stack.client.request(method, path, json=body, headers=stack.auth(role))
    assert r.status_code == 200


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
def test_no_token_is_401(stack, method, path, body):
    r = stack.client.request(method, path, json=body)
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"


# ---- list, filters, sort, paging --------------------------------------------------------


def test_list_returns_every_active_security_in_reference_order(stack):
    page = stack.client.get("/api/securities", headers=stack.auth()).json()
    assert refs(page) == [f"2026_01_{i:03d}" for i in range(1, 6)]
    assert page["total"] == 5 and page["next_cursor"] is None


def test_list_items_carry_no_database_id(stack):
    item = stack.client.get("/api/securities", headers=stack.auth()).json()["items"][0]
    assert "id" not in item and item["amount"] == 123457 and item["status"] == "Active"


def test_status_and_date_filters(stack):
    h = stack.auth()
    assert refs(stack.client.get("/api/securities?status=Active", headers=h).json()) == [
        "2026_01_001",
        "2026_01_002",
        "2026_01_005",
    ]
    got = stack.client.get(
        "/api/securities?due_from=2026-05-01&due_to=2026-06-30", headers=h
    ).json()
    assert refs(got) == ["2026_01_001", "2026_01_002"]  # no due date: excluded
    got = stack.client.get("/api/securities?giving_to=2025-12-31", headers=h).json()
    assert refs(got) == ["2026_01_004"]


def test_sort_by_due_date_puts_securities_without_one_last_either_way(stack):
    h = stack.auth()
    asc = refs(stack.client.get("/api/securities?sort=due_date", headers=h).json())
    desc = refs(stack.client.get("/api/securities?sort=due_date&order=desc", headers=h).json())
    assert asc == ["2026_01_004", "2026_01_001", "2026_01_002", "2026_01_005", "2026_01_003"]
    assert desc == ["2026_01_005", "2026_01_002", "2026_01_001", "2026_01_004", "2026_01_003"]


def test_sort_by_an_encrypted_column_is_done_in_the_app(stack):
    got = refs(stack.client.get("/api/securities?sort=borrower_name", headers=stack.auth()).json())
    assert got == ["2026_01_003", "2026_01_005", "2026_01_001", "2026_01_002", "2026_01_004"]


def test_paging_walks_every_security_once_and_the_cursor_holds_no_security_value(stack):
    h = stack.auth()
    seen, cursor = [], None
    while True:
        url = "/api/securities?limit=2&sort=amount&order=desc" + (
            f"&cursor={cursor}" if cursor else ""
        )
        page = stack.client.get(url, headers=h).json()
        seen += refs(page)
        cursor = page["next_cursor"]
        if cursor is None:
            break
        for banned in NPI:
            assert banned not in cursor
    assert seen == ["2026_01_005", "2026_01_004", "2026_01_003", "2026_01_002", "2026_01_001"]


def test_a_cursor_replayed_with_another_sort_is_refused(stack):
    h = stack.auth()
    cursor = stack.client.get("/api/securities?limit=2", headers=h).json()["next_cursor"]
    r = stack.client.get(f"/api/securities?limit=2&sort=amount&cursor={cursor}", headers=h)
    assert r.status_code == 400 and r.json()["code"] == "invalid_cursor"


def test_a_cursor_whose_security_was_deleted_resumes_by_offset(stack):
    h = stack.auth()
    cursor = stack.client.get("/api/securities?limit=2", headers=h).json()["next_cursor"]
    with stack.container.get_uow() as uow:
        uow.securities.delete("2026_01_002")
        uow.commit()
    page = stack.client.get(f"/api/securities?limit=2&cursor={cursor}", headers=h).json()
    assert refs(page) == ["2026_01_004", "2026_01_005"]


@pytest.mark.parametrize(
    "query", ["limit=0", "limit=501", "sort=nope", "status=Nope", "due_month=13"]
)
def test_bad_parameters_are_422(stack, query):
    assert stack.client.get(f"/api/securities?{query}", headers=stack.auth()).status_code == 422


def test_names_sent_in_the_query_string_are_ignored_not_filtered(stack):
    got = stack.client.get(
        "/api/securities?borrower_name=ravi%20kumar", headers=stack.auth()
    ).json()
    assert len(got["items"]) == 5


# ---- search -----------------------------------------------------------------------------


def test_search_filters_on_names_and_groups_in_the_body(stack):
    h = stack.auth()
    got = stack.client.post(
        "/api/securities/search", json={"depositor_name": "Meera Iyer"}, headers=h
    ).json()
    assert refs(got) == ["2026_01_001", "2026_01_002", "2026_01_005"]
    got = stack.client.post(
        "/api/securities/search",
        json={"borrower_group": "das circle", "status": "Overdue"},
        headers=h,
    ).json()
    assert refs(got) == ["2026_01_004"]
    got = stack.client.post(
        "/api/securities/search", json={"borrower_name": "nobody"}, headers=h
    ).json()
    assert got["items"] == [] and got["total"] == 0


def test_search_pages_with_a_cursor_bound_to_the_body_filters(stack):
    h = stack.auth()
    body = {"depositor_name": "meera iyer"}
    first = stack.client.post("/api/securities/search?limit=2", json=body, headers=h).json()
    assert refs(first) == ["2026_01_001", "2026_01_002"]
    for banned in NPI:
        assert banned not in first["next_cursor"]
    second = stack.client.post(
        f"/api/securities/search?limit=2&cursor={first['next_cursor']}", json=body, headers=h
    ).json()
    assert refs(second) == ["2026_01_005"] and second["next_cursor"] is None
    other = stack.client.post(
        f"/api/securities/search?limit=2&cursor={first['next_cursor']}",
        json={"depositor_name": "john dsouza"},
        headers=h,
    )
    assert other.status_code == 400 and other.json()["code"] == "invalid_cursor"


def test_search_validation_error_never_echoes_the_rejected_name(stack):
    r = stack.client.post(
        "/api/securities/search", json={"borrower_name": "ravi kumar" * 30}, headers=stack.auth()
    )
    assert r.status_code == 422 and "ravi" not in r.text


# ---- detail -----------------------------------------------------------------------------


def test_detail_and_unknown_reference(stack):
    h = stack.auth()
    body = stack.client.get("/api/securities/2026_01_003", headers=h).json()
    assert body["borrower_name"] == "anil das" and body["due_date"] is None
    assert body["paidoff_pending"] is False and body["is_active"] is True
    r = stack.client.get("/api/securities/2026_01_999", headers=h)
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert "2026_01_999" not in r.text


def test_detail_says_when_a_paidoff_report_is_pending(stack):
    from decimal import Decimal

    from loan_manager.application.dtos.security_dto import PaidOffRequestDTO
    from loan_manager.application.event_bus import EventBus
    from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff

    MarkPaidOff(stack.container.get_uow, EventBus()).execute(
        "2026_01_001",
        PaidOffRequestDTO(
            paidoff_date=date(2026, 5, 1), interest_rate=Decimal("2"), commission_rate=Decimal("1")
        ),
    )
    h = stack.auth()
    assert (
        stack.client.get("/api/securities/2026_01_001", headers=h).json()["paidoff_pending"] is True
    )
    assert (
        stack.client.get("/api/securities/2026_01_002", headers=h).json()["paidoff_pending"]
        is False
    )


# ---- facets -----------------------------------------------------------------------------


def test_facets_for_values_dates_and_blanks(stack):
    h = stack.auth()
    status = stack.client.get("/api/securities/facets?field=status", headers=h).json()
    assert status["kind"] == "values" and status["values"] == ["Active", "Overdue", "Pending"]
    group = stack.client.get("/api/securities/facets?field=depositor_group", headers=h).json()
    assert group["values"] == ["dsouza set", "iyer trust"] and group["has_blank"] is True
    due = stack.client.get("/api/securities/facets?field=due_date", headers=h).json()
    assert due["kind"] == "dates" and due["years"] == {"2026": [2, 5, 6, 8]} and due["has_blank"]
    amount = stack.client.get("/api/securities/facets?field=amount", headers=h).json()
    assert amount["values"][0] == 123457


def test_facets_refuse_a_field_off_the_list(stack):
    assert (
        stack.client.get("/api/securities/facets?field=id", headers=stack.auth()).status_code == 422
    )
    assert stack.client.get("/api/securities/facets", headers=stack.auth()).status_code == 422


# ---- lookups ----------------------------------------------------------------------------


def test_lookup_returns_the_whole_sorted_list(stack):
    got = stack.client.get("/api/lookups/borrower_group", headers=stack.auth()).json()
    assert got == {
        "field": "borrower_group",
        "values": [{"value": v, "group": None} for v in ("das circle", "khan clan", "sharma fund")],
    }


def test_a_borrower_lookup_gives_each_name_its_group(stack):
    got = stack.client.get("/api/lookups/borrower_name", headers=stack.auth()).json()["values"]
    assert {"value": "ravi kumar", "group": "sharma fund"} in got
    assert {"value": "omar sheikh", "group": "khan clan"} in got
    assert got == sorted(got, key=lambda e: (e["value"], e["group"] or ""))


def test_a_depositor_lookup_gives_its_group_which_may_be_null(stack):
    got = stack.client.get("/api/lookups/depositor_name", headers=stack.auth()).json()["values"]
    assert got == [
        {"value": "john dsouza", "group": None},
        {"value": "john dsouza", "group": "dsouza set"},
        {"value": "meera iyer", "group": "iyer trust"},
    ]  # one name under two groups: two entries, nothing merged


def test_lookup_query_count_is_exact_and_does_not_grow(stack):
    h = stack.auth()
    small = _count(stack, lambda: stack.client.get("/api/lookups/borrower_name", headers=h))
    _seed(stack.container, [ROWS[i % 5] for i in range(40)], start=5)
    big = _count(stack, lambda: stack.client.get("/api/lookups/borrower_name", headers=h))
    assert small == big == 2  # the membership lookup, and ONE read of the ledger


@pytest.mark.parametrize("field", ["amount", "id", "borrower_name_ct", "metadata", "nope"])
def test_lookup_off_the_allow_list_is_404(stack, field):
    r = stack.client.get(f"/api/lookups/{field}", headers=stack.auth())
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_lookup_ignores_a_typed_fragment_in_the_query_string(stack):
    got = stack.client.get("/api/lookups/borrower_name?q=ravi", headers=stack.auth()).json()
    assert len(got["values"]) == 5


def test_lookup_active_only_false_includes_inactive_securities(stack):
    with stack.container.get_uow() as uow:
        uow.securities.set_inactive("2026_01_003")
        uow.commit()
    h = stack.auth()

    def names(url: str) -> set[str]:
        return {e["value"] for e in stack.client.get(url, headers=h).json()["values"]}

    assert "anil das" not in names("/api/lookups/borrower_name")
    assert "anil das" in names("/api/lookups/borrower_name?active_only=false")


# ---- parity -----------------------------------------------------------------------------


def test_http_and_use_case_give_the_same_rows(stack):
    dto = GetSecurityPage(stack.container.get_uow, stack.container.clock).execute(
        SecurityPageQueryDTO(
            filters=SecurityFilterDTO(depositor_name="john dsouza"), sort="amount", descending=True
        )
    )
    http = stack.client.post(
        "/api/securities/search",
        json={"depositor_name": "john dsouza", "sort": "amount", "order": "desc"},
        headers=stack.auth(),
    ).json()
    assert http["total"] == dto.total == 2
    for sent, expected in zip(http["items"], dto.items, strict=True):
        assert sent == expected.model_dump(mode="json", include=set(sent))
        assert sent["amount"] == expected.amount


# ---- query count (the N+1 rule) ---------------------------------------------------------


def _count(stack, request) -> int:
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


def test_list_query_count_is_exact_and_does_not_grow_with_the_rows(stack):
    h = stack.auth()
    small = _count(stack, lambda: stack.client.get("/api/securities?limit=500", headers=h))
    _seed(stack.container, [ROWS[i % 5] for i in range(40)], start=5)
    big = _count(stack, lambda: stack.client.get("/api/securities?limit=500", headers=h))
    assert small == big == 2  # the membership lookup, and ONE read of the ledger
    assert (
        _count(stack, lambda: stack.client.post("/api/securities/search", json={}, headers=h))
        == big
    )
    assert (
        _count(stack, lambda: stack.client.get("/api/securities/facets?field=due_date", headers=h))
        == big
    )


# ---- the log never holds a name, a group or an amount -----------------------------------


def test_the_server_log_holds_no_name_group_or_amount(stack, caplog):
    h = stack.auth()
    with caplog.at_level(logging.DEBUG):
        stack.client.get("/api/securities?sort=amount&limit=2", headers=h)
        stack.client.post("/api/securities/search", json={"borrower_name": "ravi kumar"}, headers=h)
        stack.client.post(
            "/api/securities/search", json={"borrower_name": "ravi kumar" * 30}, headers=h
        )
        stack.client.get("/api/securities/2026_01_001", headers=h)
        stack.client.get("/api/securities/facets?field=borrower_name", headers=h)
        stack.client.get("/api/lookups/depositor_name", headers=h)
        stack.client.get("/api/lookups/amount", headers=h)
    text = "\n".join(r.getMessage() for r in caplog.records).lower()
    for banned in NPI:
        assert banned not in text
