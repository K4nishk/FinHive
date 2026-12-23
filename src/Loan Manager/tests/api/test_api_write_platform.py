"""Wave 3, lane W0: the platform the write endpoints of wave 3b stand on.

- If-Match and ETag (KCH-121, Q43): `etag_for`, `require_if_match` (428), a stale write (409
  `edit_conflict`, the current version and no row data), and the version on the read responses;
- the one 202 response (`PendingApproval` and its `Location` header);
- a body cap for each route (256 KiB by default, 5 MiB for `/api/imports`).

The routes under test are probes under /api/_probe (and one at /api/imports) on the real app
factory; the read-side tests go through the real Container on a throwaway ledger.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, HTTPException, Request
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api import middleware
from loan_manager.api.app import create_app, service_routers
from loan_manager.api.concurrency import WRITE_ERRORS, IfMatchDep, etag_for, require_if_match
from loan_manager.api.models.common import (
    ACCEPTED_RESPONSES,
    PendingApproval,
    accepted_for_approval,
)
from loan_manager.application.errors import StaleVersionError
from loan_manager.application.interfaces.identity import (
    InvalidTokenError,
    Membership,
    Role,
    VerifiedIdentity,
)
from loan_manager.container import Container
from loan_manager.domain.entities.report import Report, ReportRecord
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.report_id import ReportId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportStatus,
    SecurityStatus,
)
from loan_manager.infrastructure.database.session import DatabaseSession

NAME = "zorbaxquill"  # fake NPI that must never appear in an error body
DEPOSITOR = "wendelmarsh"
AMOUNT = 7654321
REF = "2026_05_001"
RPT = "RPT_20260501_001"
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}


# ---- etag_for and require_if_match -----------------------------------------------------


def test_the_etag_is_the_version_in_a_v_tag_with_its_quotes():
    assert etag_for(1) == '"v1"'
    assert etag_for(42) == '"v42"'


def test_if_match_returns_the_version_it_names():
    assert require_if_match('"v7"') == 7
    assert require_if_match('  "v123456789" ') == 123456789  # whitespace around it is fine


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "   ",
        "v7",  # no quotes
        '"7"',  # no v
        '"v"',
        '"vx"',
        '"v-1"',
        '"v+1"',
        '"v1.5"',
        '"v1234567890"',  # ten digits: not a count of edits
        'W/"v7"',  # weak validator: If-Match needs a strong one
        "*",
        '"v1", "v2"',  # a list
        '"v7"x',
        '"v7"\n"v8"',  # a second tag after a newline
    ],
)
def test_a_missing_or_malformed_if_match_is_428(header):
    with pytest.raises(HTTPException) as refused:
        require_if_match(header)
    assert refused.value.status_code == 428


# ---- through the app: 428, 409 ---------------------------------------------------------


class _Provider:
    name = "local"

    def verify(self, token: str) -> VerifiedIdentity:
        raise InvalidTokenError("not used")


class _Members:
    def for_user(self, user_id: str):  # pragma: no cover - the probes take no sign-in
        return None


def _probe_router() -> APIRouter:
    router = APIRouter(prefix="/api/_probe")

    @router.put("/rows/{n}", responses=WRITE_ERRORS)
    def put_row(n: int, version: IfMatchDep) -> dict:
        if version != 5:  # the stored version, in this probe
            raise StaleVersionError(5)
        return {"wrote": version}

    @router.post("/queue", status_code=202, responses=ACCEPTED_RESPONSES)
    def queue():
        return accepted_for_approval("RPT_20261201_007")

    @router.post("/big")
    async def big(request: Request) -> dict:
        return {"bytes": len(await request.body())}

    return router


def _imports_router() -> APIRouter:
    router = APIRouter(prefix="/api/imports")

    @router.post("")
    async def upload(request: Request) -> dict:
        return {"bytes": len(await request.body())}

    @router.post("/{import_id}/commit")
    async def commit(import_id: str, request: Request) -> dict:
        return {"bytes": len(await request.body())}

    return router


@pytest.fixture
def probe() -> TestClient:
    container = SimpleNamespace(
        identity_provider=lambda: _Provider(), memberships=lambda: _Members()
    )
    app = create_app(container, extra_routers=(_probe_router(), _imports_router()))
    return TestClient(app, raise_server_exceptions=False)


def test_a_write_with_no_if_match_is_428_if_match_required(probe):
    response = probe.put("/api/_probe/rows/1")

    assert response.status_code == 428
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "if_match_required"


def test_a_write_with_a_malformed_if_match_is_428_and_never_echoes_it(probe):
    response = probe.put("/api/_probe/rows/1", headers={"If-Match": "W/\"zorbaxquill\""})

    assert response.status_code == 428
    assert response.json()["code"] == "if_match_required"
    assert "zorbaxquill" not in response.text


def test_a_write_with_the_current_version_goes_through(probe):
    response = probe.put("/api/_probe/rows/1", headers={"If-Match": '"v5"'})

    assert response.status_code == 200
    assert response.json() == {"wrote": 5}


def test_a_stale_version_is_409_edit_conflict_with_the_current_version_only(probe):
    response = probe.put("/api/_probe/rows/1", headers={"If-Match": '"v2"'})

    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "edit_conflict"
    assert body["current_version"] == 5
    assert set(body) == {"type", "title", "status", "code", "detail", "current_version"}
    assert body["detail"] is None  # nothing about the row but its version


def test_a_stale_write_to_a_real_security_is_409_and_the_body_holds_no_security_value(stack):
    """End to end: the repository's compare-and-swap raises, the handler answers."""
    router = APIRouter(prefix="/api/_probe")

    @router.put("/securities/{ref}")
    def put_security(ref: str, version: IfMatchDep) -> dict:
        with stack.container.get_uow() as uow:
            security = uow.securities.get_by_reference_id(ref)
            security.amount = Money(1)
            security.updated_at = datetime(2026, 5, 2)
            uow.securities.update(security, expected_version=version)
            uow.commit()
        return {"ok": True}

    client = TestClient(
        create_app(stack.container, extra_routers=(router,)), raise_server_exceptions=False
    )
    with stack.container.get_uow() as uow:  # someone else edits first: the security is at version 2
        uow.securities.set_inactive(REF)
        uow.commit()

    stale = client.put(f"/api/_probe/securities/{REF}", headers={"If-Match": '"v1"'})
    fresh = client.put(f"/api/_probe/securities/{REF}", headers={"If-Match": '"v2"'})

    assert stale.status_code == 409 and stale.json()["current_version"] == 2
    for secret in (NAME, DEPOSITOR, str(AMOUNT), REF):
        assert secret not in stale.text
    assert fresh.status_code == 200  # naming the current version works


def test_409_and_428_are_documented_on_a_write_route(probe):
    document = probe.get("/api/openapi.json").json()
    responses = document["paths"]["/api/_probe/rows/{n}"]["put"]["responses"]

    assert {"409", "428"} <= set(responses)
    assert "current_version" in document["components"]["schemas"]["Problem"]["properties"]


# ---- the 202 ---------------------------------------------------------------------------


def test_a_queued_change_is_202_with_the_pending_body_and_a_location_to_the_approval(probe):
    response = probe.post("/api/_probe/queue")

    assert response.status_code == 202
    assert response.json() == {"report_id": "RPT_20261201_007", "status": "pending"}
    assert response.headers["location"] == "/api/approvals/RPT_20261201_007"


def test_the_pending_approval_model_is_pending_and_nothing_else():
    assert PendingApproval(report_id="RPT_20261201_007").model_dump() == {
        "report_id": "RPT_20261201_007",
        "status": "pending",
    }
    with pytest.raises(ValueError):
        PendingApproval(report_id="RPT_20261201_007", status="approved")


def test_the_202_is_documented_with_its_model_and_location_header(probe):
    document = probe.get("/api/openapi.json").json()
    accepted = document["paths"]["/api/_probe/queue"]["post"]["responses"]["202"]

    assert accepted["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PendingApproval"
    }
    assert "Location" in accepted["headers"]


# ---- body caps -------------------------------------------------------------------------

DEFAULT_CAP = 256 * 1024
IMPORT_CAP = 5 * 1024 * 1024


def test_a_normal_route_takes_exactly_256_kib_and_refuses_one_byte_more(probe):
    ok = probe.post("/api/_probe/big", content=b"x" * DEFAULT_CAP)
    over = probe.post("/api/_probe/big", content=b"x" * (DEFAULT_CAP + 1))

    assert ok.status_code == 200 and ok.json() == {"bytes": DEFAULT_CAP}
    assert over.status_code == 413
    assert over.json()["code"] == "payload_too_large"


def test_the_import_route_takes_more_than_256_kib(probe):
    response = probe.post("/api/imports", content=b"x" * (DEFAULT_CAP + 1))

    assert response.status_code == 200
    assert response.json() == {"bytes": DEFAULT_CAP + 1}


def test_the_import_route_takes_exactly_5_mib_and_refuses_one_byte_more(probe):
    ok = probe.post("/api/imports", content=b"x" * IMPORT_CAP)
    over = probe.post("/api/imports", content=b"x" * (IMPORT_CAP + 1))

    assert ok.status_code == 200 and ok.json() == {"bytes": IMPORT_CAP}
    assert over.status_code == 413
    assert over.json()["code"] == "payload_too_large"


def test_a_streamed_import_body_is_capped_too(probe):
    """No Content-Length (chunked): the cap is applied as the body arrives."""

    def chunks(total: int):
        sent = 0
        while sent < total:
            piece = min(64 * 1024, total - sent)
            sent += piece
            yield b"x" * piece

    ok = probe.post("/api/imports", content=chunks(IMPORT_CAP))
    over = probe.post("/api/imports", content=chunks(IMPORT_CAP + 1))

    assert ok.status_code == 200
    assert over.status_code == 413


def test_only_the_import_route_has_the_larger_cap(probe):
    # a route under the import path keeps the default, and so does a look-alike path
    sub = probe.post("/api/imports/abc/commit", content=b"x" * (DEFAULT_CAP + 1))
    twin = probe.post("/api/imports-x", content=b"x" * (DEFAULT_CAP + 1))

    assert sub.status_code == 413
    assert twin.status_code in (404, 413)  # no such route; never the import cap
    assert middleware.body_cap_for("/api/imports") == IMPORT_CAP
    assert middleware.body_cap_for("/api/imports/") == IMPORT_CAP  # a trailing slash
    assert middleware.body_cap_for("/api/imports/abc/commit") == DEFAULT_CAP
    assert middleware.body_cap_for("/api/securities/search") == DEFAULT_CAP


def test_the_default_cap_is_read_when_the_request_arrives(probe, monkeypatch):
    monkeypatch.setattr(middleware, "MAX_BODY_BYTES", 1000)

    assert probe.post("/api/_probe/big", content=b"x" * 1001).status_code == 413
    assert probe.post("/api/_probe/big", content=b"x" * 1000).status_code == 200


# ---- the version on the read responses -------------------------------------------------


def _security(ref: str, amount: int) -> Security:
    now = datetime(2026, 5, 1)
    return Security(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=NAME,
        borrower_group="grpvermillion",
        depositor_name=DEPOSITOR,
        depositor_group=None,
        amount=Money(amount),
        giving_date=date(2026, 1, 1),
        due_period=None,
        due_date=date(2026, 8, 1),
        status=SecurityStatus.ACTIVE,
        is_active=True,
        created_at=now,
        updated_at=now,
    )


def _report() -> Report:
    now = datetime(2026, 5, 1)
    records = [
        ReportRecord(
            id=None,
            report_id=RPT,
            reference_id=ref,
            borrower_name=NAME,
            depositor_name=DEPOSITOR,
            depositor_group=None,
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
        for ref in (REF, "2026_05_002")
    ]
    return Report(
        id=None,
        report_id=ReportId(RPT),
        report_mode=CalculationMode.MONTHLY,
        status=ReportStatus.PENDING,
        records=records,
        created_at=now,
        updated_at=now,
        actor=ReportActor.FORM,
    )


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
    with container.get_uow() as uow:
        uow.securities.add(_security(REF, AMOUNT))
        uow.securities.add(_security("2026_05_002", 1234567))
        uow.reports.save(_report())
        uow.commit()

    s = SimpleNamespace(container=container)
    s.client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


@pytest.mark.parametrize("role", list(Role))
def test_the_security_detail_carries_its_version_in_the_body_and_the_etag(stack, role):
    response = stack.client.get(f"/api/securities/{REF}", headers=stack.auth(role))

    assert response.status_code == 200
    assert response.json()["row_version"] == 1
    assert response.headers["etag"] == '"v1"'


def test_the_etag_follows_the_version_after_a_write(stack):
    with stack.container.get_uow() as uow:
        uow.securities.set_inactive(REF)  # Q43: a write raises the version
        uow.commit()

    response = stack.client.get(f"/api/securities/{REF}", headers=stack.auth())

    assert response.json()["row_version"] == 2
    assert response.headers["etag"] == '"v2"'
    assert require_if_match(response.headers["etag"]) == 2  # what a client sends back


def test_every_security_in_the_list_carries_its_version(stack):
    with stack.container.get_uow() as uow:
        uow.securities.set_inactive("2026_05_002")  # inactive: leaves the list
        uow.commit()
        uow.securities.add(_security("2026_05_003", 5))
        uow.commit()
    with stack.container.get_uow() as uow:
        uow.securities.bulk_update_status([(REF, SecurityStatus.OVERDUE)])
        uow.commit()

    items = stack.client.get("/api/securities", headers=stack.auth()).json()["items"]

    assert {i["reference_id"]: i["row_version"] for i in items} == {REF: 2, "2026_05_003": 1}


def test_the_search_results_carry_their_version(stack):
    items = stack.client.post("/api/securities/search", json={}, headers=stack.auth()).json()[
        "items"
    ]

    assert [i["row_version"] for i in items] == [1, 1]


def test_every_report_record_carries_its_version(stack):
    with stack.container.get_uow() as uow:
        first = uow.reports.get_by_report_id(RPT).records[0].id
        uow.reports.update_record(first, {"extension_period": 6})
        uow.commit()

    page = stack.client.get(f"/api/reports/{RPT}/records", headers=stack.auth()).json()
    approval = stack.client.get(f"/api/approvals/{RPT}", headers=stack.auth()).json()

    assert [r["row_version"] for r in page["items"]] == [2, 1]
    assert [r["row_version"] for r in approval["records"]] == [2, 1]
