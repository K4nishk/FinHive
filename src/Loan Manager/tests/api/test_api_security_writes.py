"""Wave 3, lane W-L: the security write endpoints, through the real Container on a throwaway ledger.

Per route (wave 2's definition of done): the happy path and its body, each refusal with its
stable code, If-Match (missing 428, stale 409), a role test (a viewer gets 403, no token 401),
nothing written on a refusal, and no name or amount in any error body.

The ledger is seeded through the repository; the routes under test do the writing. The clock is
fixed at TODAY, so what is overdue does not move with the date the suite runs on.
"""

from __future__ import annotations

import logging
import secrets
import threading
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.dtos.security_dto import (
    PaidOffRequestDTO,
    SecurityCreateDTO,
    SecurityUpdateDTO,
)
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.undo_approved_report import UndoApprovedReport
from loan_manager.application.use_cases.securities.create_security import CreateSecurity
from loan_manager.application.use_cases.securities.delete_security import DeleteSecurity
from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff
from loan_manager.application.use_cases.securities.propose_bulk_extend import ProposeBulkExtend
from loan_manager.application.use_cases.securities.propose_security_deletion import (
    ProposeSecurityDeletion,
)
from loan_manager.application.use_cases.securities.update_security import UpdateSecurity
from loan_manager.container import Container
from loan_manager.domain.entities.security import Security
from loan_manager.domain.services.reference_id_service import ReferenceIdService
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportStatus,
    SecurityStatus,
)
from loan_manager.infrastructure.database.models import SecurityModel
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.recovery.backup_service import BackupService
from loan_manager.infrastructure.recovery.recovery_service import RecoveryService

TODAY = date(2026, 5, 15)
NOW = datetime(2026, 5, 1)
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
# Fake NPI that must never come back in an error body.
NAME = "zorbaxquill"
GROUP = "wendelmarsh"
AMOUNT = 7654321

A, B, C, D, E = (f"2026_05_{n:03d}" for n in range(1, 6))
# ref, borrower, group, depositor, depositor group, amount, giving date, due date, status
SEED = [
    (
        A,
        "ravi kumar",
        "sharma",
        "meera iyer",
        "iyer",
        100000,
        date(2026, 5, 1),
        date(2026, 9, 15),
        SecurityStatus.ACTIVE,
    ),
    (
        B,
        "sita rao",
        "sharma",
        "meera iyer",
        None,
        200000,
        date(2026, 1, 1),
        date(2026, 4, 1),
        SecurityStatus.OVERDUE,
    ),
    (
        C,
        "anil das",
        "das",
        "john dsouza",
        None,
        300000,
        date(2026, 2, 1),
        None,
        SecurityStatus.OVERDUE,
    ),
    (
        D,
        "zoya khan",
        "das",
        "john dsouza",
        "dsouza",
        400000,
        date(2026, 4, 1),
        date(2026, 8, 1),
        SecurityStatus.ACTIVE,
    ),
    (
        E,
        "omar sheikh",
        "khan",
        "meera iyer",
        None,
        500000,
        date(2026, 1, 1),
        date(2026, 3, 1),
        SecurityStatus.PAIDOFF,
    ),
]
ARCHIVED = E


def _security(row) -> Security:
    ref, b, bg, d, dg, amount, giving, due, status = row
    return Security(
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
        status=status,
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
            uow.securities.add(_security(row))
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


def v(version: int) -> dict:
    return {"If-Match": f'"v{version}"'}


def get(stack, ref: str) -> dict:
    return stack.client.get(f"/api/securities/{ref}", headers=stack.auth()).json()


def ledger(stack) -> list[tuple]:
    """Every security row, archived included, as plain values: what a refused write must not move."""
    with stack.container.get_uow() as uow:
        rows = uow.session.query(SecurityModel).order_by(SecurityModel.reference_id).all()
        return [
            (
                r.reference_id,
                r.row_version,
                r.borrower_name,
                r.depositor_group,
                r.amount,
                r.giving_date,
                r.due_date,
                r.status,
                r.is_active,
            )
            for r in rows
        ]


def pending_reports(stack):
    with stack.container.get_uow() as uow:
        return uow.reports.get_all_pending()


def new_security(**over) -> dict:
    body = {
        "borrower_name": "Priya Nair",
        "borrower_group": "Nair Fund",
        "depositor_name": "Ketan Shah",
        "depositor_group": "Shah Trust",
        "amount": 250000,
        "giving_date": "2026-05-10",
        "due_period": 6,
    }
    body.update(over)
    return {k: x for k, x in body.items() if x is not None}


# ---- roles: every write route ---------------------------------------------------------------

# (name, method, path, body, needs If-Match)
WRITES = [
    ("create", "POST", "/api/securities", new_security(), False),
    ("patch", "PATCH", f"/api/securities/{A}", {"amount": 150000}, True),
    ("delete", "DELETE", f"/api/securities/{A}", None, True),
    ("bulk-delete", "POST", "/api/securities/bulk-delete", {"reference_ids": [A, D]}, False),
    (
        "paid-off",
        "POST",
        f"/api/securities/{A}/paid-off",
        {"paidoff_date": "2026-05-20", "interest_rate": "12"},
        False,
    ),
    (
        "extend-one",
        "POST",
        "/api/securities/extend",
        {"reference_ids": [A], "extension_period": 2, "interest_rate": "12"},
        False,
    ),
    (
        "extend-many",
        "POST",
        "/api/securities/extend",
        {"reference_ids": [A, D], "extension_period": 2, "interest_rate": "12"},
        False,
    ),
]
WRITE_IDS = [w[0] for w in WRITES]


def send(stack, write, headers):
    _, method, path, body, needs_version = write
    sent = dict(headers)
    if needs_version:
        sent.update(v(1))
    return stack.client.request(method, path, json=body, headers=sent)


@pytest.mark.parametrize("write", WRITES, ids=WRITE_IDS)
def test_a_viewer_gets_403_on_every_write_route_and_nothing_changes(stack, write):
    before, reports = ledger(stack), len(pending_reports(stack))

    r = send(stack, write, stack.auth(Role.VIEWER))

    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert ledger(stack) == before and len(pending_reports(stack)) == reports


@pytest.mark.parametrize("write", WRITES, ids=WRITE_IDS)
def test_no_token_is_401_on_every_write_route(stack, write):
    before = ledger(stack)

    r = send(stack, write, {})

    assert r.status_code == 401 and r.json()["code"] == "invalid_token"
    assert ledger(stack) == before


@pytest.mark.parametrize("role", [Role.OWNER, Role.BOOKKEEPER])
@pytest.mark.parametrize("write", WRITES, ids=WRITE_IDS)
def test_the_owner_and_the_bookkeeper_may_write(stack, write, role):
    r = send(stack, write, stack.auth(role))

    assert r.status_code in (200, 201, 202, 204), r.text


@pytest.mark.parametrize("write", [w for w in WRITES if w[4]], ids=lambda w: w[0])
def test_the_role_is_checked_before_if_match(stack, write):
    """A viewer with no If-Match is told 403, not 428: it learns nothing of how to write."""
    _, method, path, body, _ = write

    r = stack.client.request(method, path, json=body, headers=stack.auth(Role.VIEWER))

    assert r.status_code == 403


# ---- create ---------------------------------------------------------------------------------


def test_create_gives_201_the_reference_id_a_version_etag_and_a_location(stack):
    r = stack.client.post("/api/securities", json=new_security(), headers=stack.auth())

    assert r.status_code == 201
    body = r.json()
    assert body["reference_id"] == "2026_05_001" or body["reference_id"].startswith("2026_05_")
    assert body["row_version"] == 1 and r.headers["etag"] == '"v1"'
    assert r.headers["location"] == f"/api/securities/{body['reference_id']}"
    assert "id" not in body
    assert body["status"] == "Active" and body["paidoff_pending"] is False
    assert get(stack, body["reference_id"])["amount"] == 250000


def test_create_lowercases_names_and_groups_at_write(stack):
    r = stack.client.post(
        "/api/securities",
        json=new_security(
            borrower_name="  PRIYA Nair ", depositor_name="KETAN Shah", depositor_group="SHAH Trust"
        ),
        headers=stack.auth(),
    )

    stored = get(stack, r.json()["reference_id"])
    assert stored["borrower_name"] == "priya nair"
    assert stored["borrower_group"] == "nair fund"
    assert stored["depositor_name"] == "ketan shah"
    assert stored["depositor_group"] == "shah trust"


def test_create_derives_the_due_date_from_the_due_period(stack):
    r = stack.client.post(
        "/api/securities",
        json=new_security(giving_date="2026-01-31", due_period=1),
        headers=stack.auth(),
    )

    assert r.json()["due_date"] == "2026-02-28"  # months, not 30 days
    assert r.json()["due_period"] == 1


def test_create_takes_a_due_date_instead_of_a_period(stack):
    r = stack.client.post(
        "/api/securities",
        json=new_security(due_period=None, due_date="2026-12-01"),
        headers=stack.auth(),
    )

    assert r.status_code == 201
    assert r.json()["due_date"] == "2026-12-01" and r.json()["due_period"] is None


def test_create_takes_both_when_they_agree_and_refuses_them_when_they_do_not(stack):
    agree = stack.client.post(
        "/api/securities",
        json=new_security(giving_date="2026-05-10", due_period=6, due_date="2026-11-10"),
        headers=stack.auth(),
    )
    clash = stack.client.post(
        "/api/securities",
        json=new_security(giving_date="2026-05-10", due_period=6, due_date="2026-10-10"),
        headers=stack.auth(),
    )

    assert agree.status_code == 201
    assert clash.status_code == 422
    assert clash.json()["errors"] == [{"loc": ["body", "due_date"], "code": "value_error"}]


def test_create_with_no_due_date_is_overdue_by_the_status_rule(stack):
    r = stack.client.post(
        "/api/securities", json=new_security(due_period=None), headers=stack.auth()
    )

    assert r.status_code == 201
    assert r.json()["due_date"] is None and r.json()["status"] == "Overdue"


def test_create_with_a_future_giving_date_is_pending(stack):
    r = stack.client.post(
        "/api/securities",
        json=new_security(giving_date="2026-06-01", due_period=3),
        headers=stack.auth(),
    )

    assert r.json()["status"] == "Pending"


def test_create_requires_the_depositor_name(stack):
    body = new_security()
    del body["depositor_name"]
    before = ledger(stack)

    r = stack.client.post("/api/securities", json=body, headers=stack.auth())

    assert r.status_code == 422
    assert {"loc": ["body", "depositor_name"], "code": "missing"} in r.json()["errors"]
    assert ledger(stack) == before


@pytest.mark.parametrize(
    "bad",
    [
        {"amount": -1},
        {"amount": "250000"},  # a string is not a number of rupees
        {"amount": 12.5},
        {"amount": True},
        {"amount": 10**12 + 1},
        {"borrower_name": "   "},
        {"borrower_name": "x" * 201},
        {"due_period": 0},
        {"due_period": 1000},
        {"giving_date": "not-a-date"},
        {"reference_id": "2026_05_900"},  # the client never picks the id
        {"row_version": 9},
        {"is_active": False},
    ],
    ids=lambda b: next(iter(b)) + "=" + repr(next(iter(b.values())))[:12],
)
def test_create_refuses_a_bad_body_and_writes_nothing(stack, bad):
    before = ledger(stack)

    r = stack.client.post("/api/securities", json=new_security(**bad), headers=stack.auth())

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert ledger(stack) == before


def test_a_refused_create_never_echoes_what_was_sent(stack):
    r = stack.client.post(
        "/api/securities",
        json=new_security(borrower_name=NAME, depositor_name=GROUP, amount=-AMOUNT),
        headers=stack.auth(),
    )

    assert r.status_code == 422
    for secret in (NAME, GROUP, str(AMOUNT)):
        assert secret not in r.text


def test_two_creates_get_two_ids_in_order(stack):
    first = stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()
    second = stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()

    assert first["reference_id"] == "2026_05_001" or first["reference_id"] < second["reference_id"]
    assert first["reference_id"] != second["reference_id"]


def test_a_deleted_securities_reference_id_is_never_minted_again(stack):
    made = stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()
    ref = made["reference_id"]
    assert (
        stack.client.delete(f"/api/securities/{ref}", headers={**stack.auth(), **v(1)}).status_code
        == 204
    )

    again = stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()

    assert again["reference_id"] != ref
    assert again["reference_id"] > ref


def test_a_deleted_securities_id_is_not_minted_again_even_when_the_counter_lagged(stack):
    """The seeded securities were written straight to the repository, so the month's counter was
    never raised. Deleting 2026_05_004 must hold the counter at 4: the next id is 5 or more,
    not 1."""
    assert (
        stack.client.delete(f"/api/securities/{D}", headers={**stack.auth(), **v(1)}).status_code
        == 204
    )

    ids = [
        stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()[
            "reference_id"
        ]
        for _ in range(2)
    ]

    assert ids[0] > D and ids[1] > ids[0]
    assert D not in ids


def test_create_is_503_with_retry_after_when_no_free_reference_id_is_found(stack, monkeypatch):
    from loan_manager.application.use_cases.securities import create_security as create_module
    from loan_manager.domain.errors import ReferenceIdUnavailableError

    def exhausted(self, dto):
        raise ReferenceIdUnavailableError(3)

    monkeypatch.setattr(create_module.CreateSecurity, "execute", exhausted)

    r = stack.client.post(
        "/api/securities", json=new_security(borrower_name=NAME), headers=stack.auth()
    )

    assert r.status_code == 503 and r.json()["code"] == "reference_id_unavailable"
    assert r.headers["retry-after"] == "1" and NAME not in r.text


def test_two_writers_creating_at_once_never_share_a_reference_id(stack):
    """API-S5, R4.1: several requests race for the next id. The unique index decides, the loser
    mints the next free id and tries again: every request is a 201 and every id is its own."""
    writers, rounds = 3, 4
    results: list[tuple[int, str | None]] = []
    lock = threading.Lock()

    def writer(barrier: threading.Barrier) -> None:
        client = TestClient(stack.app, raise_server_exceptions=False)
        headers = stack.auth()
        for _ in range(rounds):
            barrier.wait()  # every writer starts the same create together
            r = client.post("/api/securities", json=new_security(), headers=headers)
            with lock:
                results.append((r.status_code, r.json().get("reference_id")))

    barrier = threading.Barrier(writers)
    threads = [threading.Thread(target=writer, args=(barrier,)) for _ in range(writers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert [code for code, _ in results] == [201] * (writers * rounds)
    ids = [ref for _, ref in results]
    assert len(set(ids)) == len(ids)
    stored = [row[0] for row in ledger(stack)]
    assert all(ref in stored for ref in ids) and len(stored) == len(SEED) + len(ids)


# ---- patch ----------------------------------------------------------------------------------


def test_patch_without_if_match_is_428_and_writes_nothing(stack):
    before = ledger(stack)

    r = stack.client.patch(f"/api/securities/{A}", json={"amount": 1}, headers=stack.auth())

    assert r.status_code == 428 and r.json()["code"] == "if_match_required"
    assert ledger(stack) == before


def test_patch_edits_the_fields_and_returns_the_new_version(stack):
    r = stack.client.patch(
        f"/api/securities/{A}",
        json={"depositor_group": "  Iyer TRUST ", "amount": 150000, "borrower_name": "RAVI K"},
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 200
    body = r.json()
    assert body["row_version"] == 2 and r.headers["etag"] == '"v2"'
    assert body["depositor_group"] == "iyer trust" and body["borrower_name"] == "ravi k"
    assert body["amount"] == 150000 and body["paidoff_pending"] is False
    assert get(stack, A)["row_version"] == 2


def test_patch_with_a_stale_version_is_409_with_the_current_version_and_nothing_written(stack):
    assert (
        stack.client.patch(
            f"/api/securities/{A}", json={"amount": 1}, headers={**stack.auth(), **v(1)}
        ).status_code
        == 200
    )
    before = ledger(stack)

    r = stack.client.patch(
        f"/api/securities/{A}",
        json={"amount": 2, "borrower_name": NAME},
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 409
    assert r.json()["code"] == "edit_conflict" and r.json()["current_version"] == 2
    assert NAME not in r.text
    assert ledger(stack) == before


def test_a_stale_patch_is_a_409_even_when_its_body_also_breaks_a_rule(stack):
    stack.client.patch(f"/api/securities/{A}", json={"amount": 1}, headers={**stack.auth(), **v(1)})

    r = stack.client.patch(
        f"/api/securities/{A}", json={"status": "Paidoff"}, headers={**stack.auth(), **v(1)}
    )

    assert r.status_code == 409


def test_patch_refuses_reference_id_in_the_body_even_when_it_is_the_same_one(stack):
    before = ledger(stack)
    for sent in (A, "2026_05_999"):
        r = stack.client.patch(
            f"/api/securities/{A}",
            json={"reference_id": sent, "amount": 1},
            headers={**stack.auth(), **v(1)},
        )

        assert r.status_code == 422
        assert r.json()["errors"] == [{"loc": ["body"], "code": "value_error"}]
        assert A not in r.text.replace(f"/api/securities/{A}", "") and "2026_05_999" not in r.text
    assert ledger(stack) == before


@pytest.mark.parametrize(
    "body", [{}, {"amount": None}, {"nonsense": 1}, {"is_active": False}, {"row_version": 5}]
)
def test_patch_refuses_an_empty_or_unknown_body(stack, body):
    before = ledger(stack)

    r = stack.client.patch(f"/api/securities/{A}", json=body, headers={**stack.auth(), **v(1)})

    assert r.status_code == 422
    assert ledger(stack) == before


def test_patch_refuses_paidoff_as_a_status(stack):
    before = ledger(stack)

    r = stack.client.patch(
        f"/api/securities/{A}", json={"status": "Paidoff"}, headers={**stack.auth(), **v(1)}
    )

    assert r.status_code == 422
    assert r.json()["errors"] == [{"loc": ["body", "status"], "code": "status_change_refused"}]
    assert ledger(stack) == before


@pytest.mark.parametrize("ref", [B, C], ids=["past due date", "no due date"])
def test_patch_refuses_active_on_an_overdue_security_with_no_future_due_date(stack, ref):
    before = ledger(stack)

    r = stack.client.patch(
        f"/api/securities/{ref}", json={"status": "Active"}, headers={**stack.auth(), **v(1)}
    )

    assert r.status_code == 422
    assert r.json()["errors"] == [{"loc": ["body", "due_date"], "code": "future_due_date_required"}]
    assert ledger(stack) == before


def test_patch_refuses_active_when_the_new_due_date_is_not_in_the_future(stack):
    r = stack.client.patch(
        f"/api/securities/{B}",
        json={"status": "Active", "due_date": "2026-05-15"},  # today: already due
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 422


@pytest.mark.parametrize("ref", [B, C], ids=["past due date", "no due date"])
def test_patch_allows_active_on_an_overdue_security_given_a_future_due_date(stack, ref):
    r = stack.client.patch(
        f"/api/securities/{ref}",
        json={"status": "Active", "due_date": "2026-12-01"},
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 200
    assert r.json()["status"] == "Active" and r.json()["due_date"] == "2026-12-01"


@pytest.mark.parametrize("status", ["Overdue", "Pending", "Active"])
def test_patch_allows_the_other_manual_status_changes_on_a_current_security(stack, status):
    r = stack.client.patch(
        f"/api/securities/{A}", json={"status": status}, headers={**stack.auth(), **v(1)}
    )

    assert r.status_code == 200 and r.json()["status"] == status


def test_patch_of_a_new_due_date_recomputes_the_status(stack):
    r = stack.client.patch(
        f"/api/securities/{B}", json={"due_date": "2026-12-01"}, headers={**stack.auth(), **v(1)}
    )

    assert r.json()["status"] == "Active"


def test_patch_of_a_due_period_alone_moves_the_due_date_with_it(stack):
    r = stack.client.patch(
        f"/api/securities/{A}", json={"due_period": 3}, headers={**stack.auth(), **v(1)}
    )

    assert r.json()["due_period"] == 3 and r.json()["due_date"] == "2026-08-01"  # giving 1 May


def test_patch_of_a_due_period_recomputes_the_status_from_the_new_due_date(stack):
    r = stack.client.patch(
        f"/api/securities/{B}", json={"due_period": 6}, headers={**stack.auth(), **v(1)}
    )  # giving 1 Jan + 6 months = 1 July: no longer overdue on 15 May

    assert r.json()["due_date"] == "2026-07-01" and r.json()["status"] == "Active"


def test_patch_refuses_a_due_period_and_due_date_that_disagree(stack):
    before = ledger(stack)

    r = stack.client.patch(
        f"/api/securities/{A}",
        json={"due_period": 3, "due_date": "2026-09-01"},
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 422 and r.json()["errors"][0]["code"] == "due_date_mismatch"
    assert ledger(stack) == before


def test_patch_of_a_missing_security_is_404(stack):
    r = stack.client.patch(
        "/api/securities/2026_05_999", json={"amount": 1}, headers={**stack.auth(), **v(1)}
    )

    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_patch_of_an_archived_security_is_409_security_not_active(stack):
    before = ledger(stack)

    r = stack.client.patch(
        f"/api/securities/{ARCHIVED}", json={"amount": 1}, headers={**stack.auth(), **v(1)}
    )

    assert r.status_code == 409 and r.json()["code"] == "security_not_active"
    assert ledger(stack) == before


def test_two_edits_from_the_same_version_one_wins_and_one_is_told_to_reload(stack):
    first = stack.client.patch(
        f"/api/securities/{A}", json={"amount": 1}, headers={**stack.auth(), **v(1)}
    )
    second = stack.client.patch(
        f"/api/securities/{A}", json={"amount": 2}, headers={**stack.auth(), **v(1)}
    )

    assert (first.status_code, second.status_code) == (200, 409)
    assert get(stack, A)["amount"] == 1


# ---- delete ---------------------------------------------------------------------------------


def test_delete_without_if_match_is_428_and_keeps_the_security(stack):
    before = ledger(stack)

    r = stack.client.delete(f"/api/securities/{A}", headers=stack.auth())

    assert r.status_code == 428
    assert ledger(stack) == before


def test_delete_with_a_stale_version_is_409_and_keeps_the_security(stack):
    stack.client.patch(f"/api/securities/{A}", json={"amount": 1}, headers={**stack.auth(), **v(1)})
    before = ledger(stack)

    r = stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)})

    assert r.status_code == 409 and r.json()["current_version"] == 2
    assert ledger(stack) == before


def test_delete_with_the_current_version_is_204_with_no_body_and_the_security_is_gone(stack):
    r = stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)})

    assert r.status_code == 204 and r.content == b""
    assert stack.client.get(f"/api/securities/{A}", headers=stack.auth()).status_code == 404
    assert A not in [row[0] for row in ledger(stack)]


def test_delete_of_a_missing_security_is_404(stack):
    r = stack.client.delete("/api/securities/2026_05_999", headers={**stack.auth(), **v(1)})

    assert r.status_code == 404


def test_a_second_delete_of_the_same_security_is_404(stack):
    stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)})

    assert (
        stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)}).status_code
        == 404
    )


def test_a_security_in_a_pending_report_can_still_be_deleted(stack):
    paid = stack.client.post(
        f"/api/securities/{A}/paid-off",
        json={"paidoff_date": "2026-05-20", "interest_rate": "12"},
        headers=stack.auth(),
    )
    assert paid.status_code == 201

    r = stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)})

    assert r.status_code == 204
    assert len(pending_reports(stack)) == 1  # the report stays; the approval warns later


# ---- paid-off -------------------------------------------------------------------------------


def paid_off(stack, ref=A, **over):
    body = {
        "paidoff_date": "2026-05-20",
        "interest_rate": "12",
        "commission_rate": "1",
        "tds_flag": True,
    }
    body.update(over)
    return stack.client.post(f"/api/securities/{ref}/paid-off", json=body, headers=stack.auth())


def test_paid_off_gives_201_and_a_pending_daily_report_and_changes_no_security(stack):
    before = ledger(stack)

    r = paid_off(stack)

    assert r.status_code == 201
    report_id = r.json()["report_id"]
    assert r.json() == {"report_id": report_id}
    assert r.headers["location"] == f"/api/approvals/{report_id}"
    (report,) = pending_reports(stack)
    assert str(report.report_id) == report_id
    assert report.report_mode == CalculationMode.PAIDOFF and report.status == ReportStatus.PENDING
    assert [rec.reference_id for rec in report.records] == [A]
    assert ledger(stack) == before  # approval, not the request, archives the security
    assert get(stack, A)["paidoff_pending"] is True


def test_paid_off_of_a_security_with_no_due_date_is_422(stack):
    r = paid_off(stack, ref=C)

    assert r.status_code == 422
    assert r.json()["errors"] == [{"loc": ["path", "reference_id"], "code": "no_due_date"}]
    assert pending_reports(stack) == []


def test_paid_off_twice_is_409_and_one_report_waits(stack):
    assert paid_off(stack).status_code == 201

    r = paid_off(stack)

    assert r.status_code == 409 and r.json()["code"] == "paidoff_already_pending"
    assert len(pending_reports(stack)) == 1


def test_paid_off_of_a_missing_security_is_404_and_of_an_archived_security_is_409(stack):
    assert paid_off(stack, ref="2026_05_999").status_code == 404

    archived = paid_off(stack, ref=ARCHIVED)

    assert archived.status_code == 409 and archived.json()["code"] == "security_not_active"
    assert pending_reports(stack) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"interest_rate": "-1"},
        {"interest_rate": "101"},
        {"interest_rate": "2.255"},  # the report row keeps two decimals: refuse, do not round
        {"commission_rate": "1.1234"},
        {"paidoff_date": "soon"},
        {"extra": 1},
    ],
)
def test_paid_off_refuses_a_bad_body(stack, bad):
    r = paid_off(stack, **bad)

    assert r.status_code == 422
    assert pending_reports(stack) == []


# ---- bulk delete ----------------------------------------------------------------------------


def bulk_delete(stack, ids):
    return stack.client.post(
        "/api/securities/bulk-delete", json={"reference_ids": ids}, headers=stack.auth()
    )


def test_bulk_delete_is_202_with_a_delete_report_waiting_and_deletes_nothing(stack):
    before = ledger(stack)

    r = bulk_delete(stack, [A, D])

    assert r.status_code == 202
    report_id = r.json()["report_id"]
    assert r.json() == {"report_id": report_id, "status": "pending"}
    assert r.headers["location"] == f"/api/approvals/{report_id}"
    (report,) = pending_reports(stack)
    assert report.report_mode == CalculationMode.DELETE
    assert [rec.reference_id for rec in report.records] == [A, D]
    assert ledger(stack) == before
    shown = stack.client.get(f"/api/approvals/{report_id}", headers=stack.auth()).json()
    assert shown["mode"] == "Delete"


def test_bulk_delete_records_snapshot_each_security(stack):
    bulk_delete(stack, [D])

    (report,) = pending_reports(stack)
    (rec,) = report.records
    assert (rec.borrower_name, rec.borrower_group, rec.depositor_name) == (
        "zoya khan",
        "das",
        "john dsouza",
    )
    assert (rec.amount, rec.giving_date, rec.due_date) == (
        400000,
        date(2026, 4, 1),
        date(2026, 8, 1),
    )


def test_bulk_delete_names_each_security_once(stack):
    r = bulk_delete(stack, [A, A, D])

    assert r.status_code == 202
    assert [rec.reference_id for rec in pending_reports(stack)[0].records] == [A, D]


def test_bulk_delete_with_an_unknown_id_is_404_and_makes_no_report(stack):
    r = bulk_delete(stack, [A, "2026_05_999"])

    assert r.status_code == 404
    assert pending_reports(stack) == []


@pytest.mark.parametrize(
    "ids",
    [[], ["nope"], [A, "../etc"], [f"2026_05_{n:03d}" for n in range(1, 502)]],
    ids=["none", "malformed", "path trick", "501 ids"],
)
def test_bulk_delete_refuses_a_bad_list(stack, ids):
    r = bulk_delete(stack, ids)

    assert r.status_code == 422
    assert pending_reports(stack) == []


def approver(stack) -> ApproveReport:
    recovery, backup = RecoveryService(), BackupService()
    recovery.write = lambda op, data: None
    recovery.clear = lambda: None
    backup.create_backup = lambda: None
    return ApproveReport(
        stack.container.get_uow, recovery, backup, EventBus(), clock=stack.container.clock
    )


def test_approving_a_bulk_delete_removes_the_securities_and_never_mints_their_ids_again(stack):
    report_id = bulk_delete(stack, [A, D]).json()["report_id"]

    result = approver(stack).execute(report_id)

    assert result.success is True
    assert [row[0] for row in ledger(stack)] == [B, C, E]
    ids = [
        stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()[
            "reference_id"
        ]
        for _ in range(2)
    ]
    assert not {A, D} & set(ids)
    assert min(ids) > D  # the counter was held at the highest deleted id
    with stack.container.get_uow() as uow:
        assert uow.reports.get_by_report_id(report_id).status == ReportStatus.APPROVED


def test_approving_a_bulk_delete_warns_about_a_security_that_is_already_gone(stack):
    report_id = bulk_delete(stack, [A, D]).json()["report_id"]
    stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)})

    warned = approver(stack).execute(report_id)

    assert warned.success is False and warned.requires_confirmation is True
    assert warned.deleted_ref_ids == [A]
    assert D in [row[0] for row in ledger(stack)]  # nothing was deleted by the warning

    forced = approver(stack).execute(report_id, force=True)

    assert forced.success is True
    assert [row[0] for row in ledger(stack)] == [B, C, E]


def test_approving_a_bulk_delete_warns_when_another_pending_report_names_a_security(stack):
    paid_off(stack, ref=A)
    report_id = bulk_delete(stack, [A, D]).json()["report_id"]

    warned = approver(stack).execute(report_id)

    assert warned.success is False and warned.duplicate_ref_ids == [A]
    assert len(ledger(stack)) == len(SEED)


def test_a_bulk_delete_cannot_be_undone(stack):
    report_id = bulk_delete(stack, [A]).json()["report_id"]
    approver(stack).execute(report_id)

    undone = UndoApprovedReport(
        stack.container.get_uow, EventBus(), clock=stack.container.clock
    ).execute(report_id)

    assert undone.success is False and undone.reason == "unrecognized_report_mode"
    assert A not in [row[0] for row in ledger(stack)]
    with stack.container.get_uow() as uow:
        assert uow.reports.get_by_report_id(report_id).status == ReportStatus.APPROVED


# ---- extend ---------------------------------------------------------------------------------


def extend(stack, ids, headers=None, **over):
    body = {"reference_ids": ids, "extension_period": 2}
    body.update(over)
    return stack.client.post(
        "/api/securities/extend", json=body, headers={**stack.auth(), **(headers or {})}
    )


def test_extend_of_one_security_goes_through_a_report_and_answers_202_like_several(stack):
    """Q74 (W-M): one id is no longer applied at once. It needs no If-Match, because the security is
    not written; a report waits for the owner with the security's interest and cheque worked out."""
    before = ledger(stack)

    r = extend(stack, [A], interest_rate="12", tds_flag=True)

    assert r.status_code == 202
    report_id = r.json()["report_id"]
    assert r.json() == {"report_id": report_id, "status": "pending"}
    assert r.headers["location"] == f"/api/approvals/{report_id}"
    (report,) = pending_reports(stack)
    assert report.report_mode == CalculationMode.MONTHLY
    (rec,) = report.records
    assert rec.reference_id == A
    assert (rec.post_extension_giving_date, rec.post_extension_due_date) == (
        date(2026, 9, 15),
        date(2026, 11, 15),
    )
    assert (str(rec.interest_amount), str(rec.tds_amount)) == ("2000.00", "200.00")
    assert ledger(stack) == before


def test_extend_of_one_security_gives_the_same_record_as_extend_of_several(stack):
    one = extend(stack, [A], interest_rate="12", commission_rate="1").json()["report_id"]
    many = extend(stack, [A, D], interest_rate="12", commission_rate="1").json()["report_id"]

    def first(report_id):
        with stack.container.get_uow() as uow:
            rec = uow.reports.get_by_report_id(report_id).records[0]
        return {k: v for k, v in vars(rec).items() if k not in ("id", "report_id")}

    assert first(one) == first(many)


def test_extend_of_one_security_needs_no_if_match_and_ignores_one(stack):
    assert extend(stack, [A], interest_rate="12").status_code == 202
    assert extend(stack, [D], v(99), interest_rate="12").status_code == 202


@pytest.mark.parametrize("bad", [{"interest_rate": "2.2575"}, {"commission_rate": "1.1234"}])
def test_extend_refuses_a_third_decimal_and_makes_no_report(stack, bad):
    """The report row keeps NUMERIC(5, 2); amounts at the unrounded rate would disagree with it."""
    body = {"interest_rate": "12", "commission_rate": "1", **bad}
    r = extend(stack, [A, D], **body)

    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert pending_reports(stack) == []


def test_extend_and_paid_off_take_two_decimals(stack):
    assert extend(stack, [A], interest_rate="2.25", commission_rate="0.5").status_code == 202
    assert paid_off(stack, ref=D, interest_rate="2.25", commission_rate="0.5").status_code == 201


def test_extend_of_one_security_needs_an_interest_rate(stack):
    r = extend(stack, [A])

    assert r.status_code == 422
    assert pending_reports(stack) == []


def test_extend_of_one_security_in_days_is_a_daily_report(stack):
    r = extend(stack, [A], interest_rate="12", extension_period=10, extension_period_unit="days")

    assert r.status_code == 202
    (report,) = pending_reports(stack)
    assert report.report_mode == CalculationMode.DAILY
    assert report.records[0].post_extension_due_date == date(2026, 9, 25)


def test_approving_the_report_of_one_security_moves_its_dates_and_an_overdue_security_is_active_again(
    stack,
):
    report_id = extend(stack, [B], interest_rate="12").json()["report_id"]
    assert get(stack, B)["status"] == "Overdue"  # nothing is extended until the owner approves

    assert approver(stack).execute(report_id).success is True

    after = get(stack, B)  # due 1 April, today 15 May: giving date 1 April, due 1 June
    assert (after["giving_date"], after["due_date"], after["status"]) == (
        "2026-04-01",
        "2026-06-01",
        "Active",
    )


def test_extend_of_one_security_refuses_a_new_due_date_and_an_undated_security(stack):
    """Q74: a report has no way to carry a new due date, so the field is gone (422), and a security
    with no due date cannot be extended."""
    before = ledger(stack)

    sent = extend(stack, [A], interest_rate="12", new_due_date="2026-12-01")
    undated = extend(stack, [C], interest_rate="12")

    assert sent.status_code == 422
    assert undated.status_code == 422 and undated.json()["code"] in (
        "no_due_date",
        "validation_failed",
    )
    assert ledger(stack) == before and pending_reports(stack) == []


def test_extend_of_a_missing_or_archived_security_makes_no_report(stack):
    assert extend(stack, ["2026_05_999"], interest_rate="12").status_code == 404
    archived = extend(stack, [ARCHIVED], interest_rate="12")
    assert archived.status_code == 409 and archived.json()["code"] == "security_not_active"
    assert pending_reports(stack) == []


def test_extend_naming_one_security_twice_is_one_security(stack):
    r = extend(stack, [A, A], interest_rate="12")

    assert r.status_code == 202
    assert [rec.reference_id for rec in pending_reports(stack)[0].records] == [A]


def test_extend_of_several_securities_is_202_with_a_monthly_report_and_changes_no_security(stack):
    before = ledger(stack)

    r = extend(stack, [A, D], interest_rate="12", tds_flag=True)

    assert r.status_code == 202
    report_id = r.json()["report_id"]
    assert r.json() == {"report_id": report_id, "status": "pending"}
    assert r.headers["location"] == f"/api/approvals/{report_id}"
    (report,) = pending_reports(stack)
    assert report.report_mode == CalculationMode.MONTHLY
    assert [rec.reference_id for rec in report.records] == [A, D]
    first = report.records[0]
    assert (first.post_extension_giving_date, first.post_extension_due_date) == (
        date(2026, 9, 15),
        date(2026, 11, 15),
    )
    assert (
        str(first.interest_amount) == "2000.00" and str(first.tds_amount) == "200.00"
    )  # 100000 x 12% x 2 / 12
    assert ledger(stack) == before


def test_extend_of_several_securities_in_days_is_a_daily_report(stack):
    r = extend(stack, [A, D], interest_rate="12", extension_period=10, extension_period_unit="days")

    assert r.status_code == 202
    (report,) = pending_reports(stack)
    assert report.report_mode == CalculationMode.DAILY
    assert report.records[0].post_extension_due_date == date(2026, 9, 25)


def test_approving_the_bulk_extend_moves_the_dates(stack):
    report_id = extend(stack, [A, D], interest_rate="12").json()["report_id"]

    assert approver(stack).execute(report_id).success is True
    assert get(stack, A)["due_date"] == "2026-11-15" and get(stack, D)["due_date"] == "2026-10-01"


def test_extend_of_several_securities_needs_no_if_match(stack):
    assert extend(stack, [A, D], interest_rate="12").status_code == 202


def test_extend_of_several_securities_needs_an_interest_rate(stack):
    r = extend(stack, [A, D])

    assert r.status_code == 422
    assert pending_reports(stack) == []


def test_extend_of_several_securities_takes_no_new_due_date(stack):
    r = extend(stack, [A, D], interest_rate="12", new_due_date="2026-12-01")

    assert r.status_code == 422
    assert pending_reports(stack) == []


@pytest.mark.parametrize(
    ("ids", "status", "code"),
    [
        ([A, C], 422, "no_due_date"),  # C has no due date to extend from
        ([A, "2026_05_999"], 404, "not_found"),
        ([A, ARCHIVED], 409, "security_not_active"),
    ],
)
def test_extend_of_several_securities_fails_whole_when_one_cannot_be_extended(
    stack, ids, status, code
):
    r = extend(stack, ids, interest_rate="12")

    assert r.status_code == status and r.json()["code"] in (code, "validation_failed")
    assert pending_reports(stack) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"extension_period": 0},
        {"extension_period": "2"},
        {"extension_period_unit": "weeks"},
        {"reference_ids": []},
    ],
)
def test_extend_refuses_a_bad_body(stack, bad):
    r = extend(stack, [A], v(1), **bad)

    assert r.status_code == 422


# ---- the contract ---------------------------------------------------------------------------


def test_every_write_route_documents_its_refusals_in_the_openapi_document(stack):
    paths = stack.client.get("/api/openapi.json").json()["paths"]

    assert {"409", "428"} <= set(paths["/api/securities/{reference_id}"]["patch"]["responses"])
    assert {"409", "428"} <= set(paths["/api/securities/{reference_id}"]["delete"]["responses"])
    assert "204" in paths["/api/securities/{reference_id}"]["delete"]["responses"]
    assert set(paths["/api/securities/bulk-delete"]["post"]["responses"]) >= {"202", "404"}
    assert (
        "200" not in paths["/api/securities/bulk-delete"]["post"]["responses"]
    )  # it never applies
    extend_responses = set(paths["/api/securities/extend"]["post"]["responses"])
    assert "202" in extend_responses and "200" not in extend_responses  # Q74: always a report
    assert "201" in paths["/api/securities"]["post"]["responses"]
    assert "201" in paths["/api/securities/{reference_id}/paid-off"]["post"]["responses"]


# ---- parity: the use case and HTTP give the same answer ------------------------------------
#
# Each route is driven twice with the same input: once over HTTP, once straight through its use
# case (the desktop's path). What the route adds is a status code and a shape, never a rule.

TWIN = "2026_05_101"  # a copy of security A, so the same edit can be applied to it by the use case
SECURITY_FIELDS = (
    "borrower_name",
    "borrower_group",
    "depositor_name",
    "depositor_group",
    "amount",
    "giving_date",
    "due_period",
    "due_date",
    "status",
)


def add_twin(stack, source: str = A) -> str:
    row = next(r for r in SEED if r[0] == source)
    with stack.container.get_uow() as uow:
        uow.securities.add(_security((TWIN, *row[1:])))
        uow.commit()
    return TWIN


def security_fields(detail) -> dict:
    data = detail if isinstance(detail, dict) else detail.model_dump(mode="json")
    return {name: data[name] for name in (*SECURITY_FIELDS, "row_version")}


def report_shape(report) -> list[tuple]:
    """A report's records without the reference ids: what two equal requests must agree on."""
    return [
        (
            rec.borrower_name,
            rec.depositor_name,
            rec.amount,
            rec.giving_date,
            rec.due_date,
            rec.extension_period,
            rec.extension_period_unit,
            rec.interest_rate,
            rec.commission_rate,
            rec.tds_flag,
            rec.interest_amount,
            rec.commission_amount,
            rec.tds_amount,
            rec.chq_amount,
            rec.post_extension_giving_date,
            rec.post_extension_due_date,
            rec.paidoff_date,
        )
        for rec in report.records
    ]


def test_create_over_http_matches_the_create_use_case(stack):
    http = stack.client.post("/api/securities", json=new_security(), headers=stack.auth())
    direct = CreateSecurity(
        stack.container.get_uow,
        ReferenceIdService(),
        stack.container.event_bus,
        stack.container.clock,
    ).execute(SecurityCreateDTO(**new_security()))

    assert http.status_code == 201
    assert security_fields(http.json()) == security_fields(direct)
    assert http.json()["reference_id"] != str(direct.reference_id)


@pytest.mark.parametrize(
    "change",
    [
        {"amount": 150000, "depositor_name": "New Depositor"},
        {"due_date": "2027-01-01", "status": "Pending"},
        {"due_period": 9},
    ],
    ids=["fields", "due-date-and-status", "due-period"],
)
def test_patch_over_http_matches_the_update_use_case(stack, change):
    twin = add_twin(stack)

    http = stack.client.patch(f"/api/securities/{A}", json=change, headers={**stack.auth(), **v(1)})
    direct = UpdateSecurity(stack.container.get_uow, stack.container.clock).execute(
        twin, SecurityUpdateDTO(**change), 1, strict=True
    )

    assert http.status_code == 200
    assert security_fields(http.json()) == security_fields(direct)


def test_delete_over_http_removes_what_the_delete_use_case_removes(stack):
    twin = add_twin(stack)

    http = stack.client.delete(f"/api/securities/{A}", headers={**stack.auth(), **v(1)})
    DeleteSecurity(stack.container.get_uow).execute(twin, 1, allow_pending=True)

    assert http.status_code == 204
    refs = [row[0] for row in ledger(stack)]
    assert A not in refs and twin not in refs
    assert len(refs) == len(SEED) - 1


def test_bulk_delete_over_http_proposes_what_the_deletion_use_case_proposes(stack):
    direct = ProposeSecurityDeletion(stack.container.get_uow, stack.container.event_bus).execute(
        [A, D]
    )
    http = bulk_delete(stack, [A, D])

    assert http.status_code == 202
    reports = {str(r.report_id): r for r in pending_reports(stack)}
    assert set(reports) == {direct.report_id, http.json()["report_id"]}
    assert report_shape(reports[direct.report_id]) == report_shape(
        reports[http.json()["report_id"]]
    )
    assert reports[direct.report_id].report_mode == reports[http.json()["report_id"]].report_mode


def test_bulk_extend_over_http_proposes_what_the_bulk_extend_use_case_proposes(stack):
    direct = ProposeBulkExtend(stack.container.get_uow, stack.container.event_bus).execute(
        [A, D],
        extension_period=2,
        unit=ExtensionPeriodUnit.MONTHS,
        interest_rate=Decimal("12"),
        commission_rate=Decimal("1"),
        tds_flag=True,
    )
    http = extend(stack, [A, D], interest_rate="12", commission_rate="1", tds_flag=True)

    assert http.status_code == 202
    reports = {str(r.report_id): r for r in pending_reports(stack)}
    mine = reports[http.json()["report_id"]]
    theirs = reports[direct.report_id]
    assert report_shape(mine) == report_shape(theirs)
    assert mine.report_mode == theirs.report_mode == CalculationMode.MONTHLY


def test_paid_off_over_http_proposes_what_the_paid_off_use_case_proposes(stack):
    twin = add_twin(stack)
    body = {
        "paidoff_date": "2026-05-20",
        "interest_rate": "12",
        "commission_rate": "1",
        "tds_flag": True,
    }

    http = paid_off(stack)
    direct = MarkPaidOff(stack.container.get_uow, stack.container.event_bus).execute(
        twin, PaidOffRequestDTO(**body)
    )

    assert http.status_code == 201
    reports = {str(r.report_id): r for r in pending_reports(stack)}
    mine = reports[http.json()["report_id"]]
    theirs = reports[direct.report_id]
    assert report_shape(mine) == report_shape(theirs)
    assert mine.report_mode == theirs.report_mode == CalculationMode.PAIDOFF


# ---- the server log and the raw ledger hold no name, group or amount -----------------------


def run_every_write_with_secrets(stack) -> None:
    """Every write route, with fake NPI in each body, accepted and refused."""
    h = stack.auth()
    secret = new_security(
        borrower_name=NAME, borrower_group=GROUP, depositor_name=NAME + "dep", amount=AMOUNT
    )
    made = stack.client.post("/api/securities", json=secret, headers=h).json()["reference_id"]
    stack.client.post("/api/securities", json={**secret, "amount": -AMOUNT}, headers=h)  # refused
    stack.client.patch(
        f"/api/securities/{made}",
        json={"borrower_name": NAME + "two", "amount": AMOUNT + 1},
        headers={**h, **v(1)},
    )
    stack.client.patch(
        f"/api/securities/{made}", json={"amount": AMOUNT}, headers={**h, **v(1)}
    )  # 409
    stack.client.patch(
        f"/api/securities/{made}", json={"reference_id": NAME}, headers={**h, **v(2)}
    )
    bulk_delete(stack, [made, B])
    bulk_delete(stack, ["2026_05_999"])  # 404
    extend(stack, [made, A], interest_rate="12")
    extend(stack, [made], extension_period=2, interest_rate="12")
    stack.client.delete(f"/api/securities/{made}", headers={**h, **v(3)})
    stack.client.delete(f"/api/securities/{made}", headers=h)  # 428
    paid_off(stack, ref=B)


def test_the_server_log_holds_no_name_group_or_amount_from_any_write(stack, caplog):
    with caplog.at_level(logging.DEBUG):
        run_every_write_with_secrets(stack)
    text = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records).lower()

    assert text  # the routes did log: the scan is not looking at nothing
    for banned in (NAME, GROUP, str(AMOUNT), str(AMOUNT + 1)):
        assert banned not in text


def test_no_write_leaves_a_name_group_or_amount_in_clear_in_the_ledger_file(stack):
    run_every_write_with_secrets(stack)
    stack.container.shutdown()  # checkpoint the write-ahead log into the file

    raw = b"".join(
        p.read_bytes()
        for p in (config.DB_PATH, config.DB_PATH.with_name(config.DB_PATH.name + "-wal"))
        if p.exists()
    )
    for banned in (NAME, GROUP, str(AMOUNT), str(AMOUNT + 1)):
        assert banned.encode() not in raw


# ---- review of 201119a ------------------------------------------------------------------------
#
# S1 to S5 and the nits: each test below fails on 201119a for the reason its name gives.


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


def make_securities(stack, n):
    return [
        stack.client.post("/api/securities", json=new_security(), headers=stack.auth()).json()[
            "reference_id"
        ]
        for _ in range(n)
    ]


def paid_off_call(ref):
    body = {"paidoff_date": "2026-05-20", "interest_rate": "12"}
    return lambda client, headers: client.post(
        f"/api/securities/{ref}/paid-off", json=body, headers=headers
    )


def pending_paid_off_for(stack, ref) -> int:
    return sum(
        1
        for rep in pending_reports(stack)
        if rep.report_mode == CalculationMode.PAIDOFF
        for rec in rep.records
        if rec.reference_id == ref
    )


def test_two_paid_offs_for_one_security_at_once_give_one_201_and_one_409_and_never_a_500(stack):
    for ref in make_securities(stack, 6):
        out = race(stack, [paid_off_call(ref), paid_off_call(ref)])

        assert sorted(out, key=str) == [(201, None), (409, "paidoff_already_pending")]
        assert pending_paid_off_for(stack, ref) == 1


def test_report_makers_at_once_all_get_their_own_report(stack):
    """Bulk delete, bulk extend and paid-off share the report counter: none is a 500."""
    refs = make_securities(stack, 4)
    for _ in range(3):
        calls = [
            lambda c, h, r=ref: c.post(
                "/api/securities/bulk-delete", json={"reference_ids": [r]}, headers=h
            )
            for ref in refs[:2]
        ] + [
            lambda c, h: c.post(
                "/api/securities/extend",
                json={"reference_ids": refs[2:], "extension_period": 1, "interest_rate": "12"},
                headers=h,
            ),
            paid_off_call(refs[3]),
        ]
        before = len(pending_reports(stack))

        out = race(stack, calls)

        assert [code for code, _ in out if code >= 500] == []
        assert len(pending_reports(stack)) - before == len([1 for code, _ in out if code < 300])
        # the paid-off for refs[3] is refused from the second round on: 409, never a 500
        assert {code for code, _ in out} <= {201, 202, 409}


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


def _lagging_ledger(stack, keep):
    """Only `keep` stay in May 2026, the month's counter never raised (as an old import left it)."""
    with stack.container.get_uow() as uow:
        for row in ledger(stack):
            if row[0] not in keep:
                uow.securities.delete(row[0])
        uow.commit()
        assert uow.security_meta.get_last_order("2026_05") is None


def _create_use_case(stack):
    return CreateSecurity(
        stack.container.get_uow,
        ReferenceIdService(),
        stack.container.event_bus,
        stack.container.clock,
    )


@pytest.mark.parametrize(
    "keep",
    [{A, B, D}, {A, B, C, D}],
    ids=["the create walks on to a free id below the deleted one", "the create walks onto it"],
)
def test_a_create_racing_a_delete_never_mints_the_deleted_id(stack, monkeypatch, keep):
    """S3, R4.1, real threads. A create has read the month's counter (empty); a DELETE of 004
    then runs; the create goes on. The delete waits for the create's write lock, or the create
    finishes first: either way 004 is never handed out again, by this create or the next."""
    from loan_manager.infrastructure.repositories import sqlalchemy_meta_repo

    _lagging_ledger(stack, keep)
    reached, release = threading.Event(), threading.Event()
    _pause_after(
        monkeypatch,
        sqlalchemy_meta_repo.SqlAlchemySecurityMetaRepository,
        "get_last_order",
        "creator",
        reached,
        release,
        wait=3,
    )
    minted: list[str] = []
    creator = threading.Thread(
        target=lambda: minted.append(
            str(_create_use_case(stack).execute(SecurityCreateDTO(**new_security())).reference_id)
        ),
        name="creator",
    )
    deleter = threading.Thread(
        target=lambda: DeleteSecurity(stack.container.get_uow).execute(D, 1, allow_pending=True),
        name="deleter",
    )
    creator.start()
    assert reached.wait(10)
    deleter.start()
    deleter.join(0.5)  # unlocked, the delete is done by now; locked, it waits for the create
    release.set()
    creator.join(30)
    deleter.join(30)

    minted.append(str(_create_use_case(stack).execute(SecurityCreateDTO(**new_security())).reference_id))
    assert len(minted) == 2 and D not in minted
    assert D not in [row[0] for row in ledger(stack)]
    with stack.container.get_uow() as uow:
        assert uow.security_meta.get_last_order("2026_05") >= 4


@pytest.mark.parametrize("ref", [B, C], ids=["past due date", "no due date"])
def test_patch_refuses_active_when_the_same_request_moves_the_giving_date_into_the_future(
    stack, ref
):
    """S2, R3.6: a future giving date made the engine say Pending and hid the past (or empty)
    due date. Judged as the security would be after the patch, it is still not Active."""
    before = ledger(stack)

    r = stack.client.patch(
        f"/api/securities/{ref}",
        json={"status": "Active", "giving_date": "2026-06-01"},
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 422
    assert r.json()["errors"] == [{"loc": ["body", "due_date"], "code": "future_due_date_required"}]
    assert ledger(stack) == before


def test_patch_allows_active_with_a_future_giving_date_when_the_due_date_is_in_the_future(stack):
    r = stack.client.patch(
        f"/api/securities/{B}",
        json={"status": "Active", "giving_date": "2026-06-01", "due_date": "2026-12-01"},
        headers={**stack.auth(), **v(1)},
    )

    assert r.status_code == 200 and r.json()["status"] == "Active"


def test_delete_of_an_archived_security_is_409_security_not_active_and_keeps_it(stack):
    """S4 (Q50, accepted 2026-12-04): the API never removes a paid-off record."""
    before = ledger(stack)

    r = stack.client.delete(f"/api/securities/{ARCHIVED}", headers={**stack.auth(), **v(1)})

    assert r.status_code == 409 and r.json()["code"] == "security_not_active"
    assert ledger(stack) == before


def test_bulk_delete_naming_an_archived_security_is_409_and_makes_no_report(stack):
    r = bulk_delete(stack, [A, ARCHIVED])

    assert r.status_code == 409 and r.json()["code"] == "security_not_active"
    assert pending_reports(stack) == []


def test_the_refusal_of_archived_deletes_is_one_flag_in_the_router(stack, monkeypatch):
    from loan_manager.api.routers import securities as securities_router

    monkeypatch.setattr(securities_router, "REFUSE_ARCHIVED_DELETES", False)

    deleted = stack.client.delete(f"/api/securities/{ARCHIVED}", headers={**stack.auth(), **v(1)})
    proposed = bulk_delete(stack, [A])

    assert deleted.status_code == 204 and proposed.status_code == 202


def test_the_openapi_document_names_the_409_of_an_archived_delete(stack):
    paths = stack.client.get("/api/openapi.json").json()["paths"]

    assert "409" in paths["/api/securities/bulk-delete"]["post"]["responses"]


def test_a_write_that_loses_a_race_to_a_delete_is_409_edit_conflict_never_a_500(
    stack, monkeypatch
):
    """S5. The security is read, a DELETE commits, then the write lands on nothing. The client
    named a version, so this is a conflict (current version 0, as a second DELETE gives): it
    reloads and finds the security gone. A 404 is what a read of a security that was never there gives."""
    from loan_manager.infrastructure.repositories import sqlalchemy_security_repo

    real = sqlalchemy_security_repo.SqlAlchemySecurityRepository.get_by_reference_id
    armed = {"on": True}

    def read_then_lose(self, ref):
        security = real(self, ref)
        if armed["on"] and ref == A:
            armed["on"] = False
            with stack.container.get_uow() as rival:
                rival.securities.delete(A)
                rival.commit()
        return security

    monkeypatch.setattr(
        sqlalchemy_security_repo.SqlAlchemySecurityRepository, "get_by_reference_id", read_then_lose
    )
    headers = {**stack.auth(), **v(1)}

    r = stack.client.patch(f"/api/securities/{A}", json={"amount": 5}, headers=headers)

    assert r.status_code == 409 and r.json()["code"] == "edit_conflict"
    assert r.json()["current_version"] == 0
    assert A not in [row[0] for row in ledger(stack)]


@pytest.mark.parametrize(
    "path,body",
    [
        ("/api/securities", new_security(giving_date="9990-01-01", due_period=999)),
        ("/api/securities", new_security(due_period=None, due_date="9999-12-31")),
        ("/api/securities", new_security(giving_date="1800-01-01")),
        (f"/api/securities/{A}/paid-off", {"paidoff_date": "9999-12-31", "interest_rate": "12"}),
    ],
    ids=["create 9990 + 999 months", "create due 9999", "create 1800", "paid-off 9999"],
)
def test_a_far_away_date_is_422_not_a_500(stack, path, body):
    headers = stack.auth()
    if path == "/api/securities/extend":
        headers = {**headers, **v(1)}

    r = stack.client.post(path, json=body, headers=headers)

    assert r.status_code == 422, r.text
    assert r.json()["code"] == "validation_failed"


def test_date_arithmetic_that_leaves_the_calendar_is_422_not_a_500(stack):
    """A security already in the ledger with a date near the end of the calendar (an old import)."""
    with stack.container.get_uow() as uow:
        uow.securities.add(
            _security(
                (
                    "2026_05_201",
                    "far borrower",
                    "fg",
                    "far depositor",
                    None,
                    1,
                    date(9999, 1, 1),
                    date(9999, 12, 31),
                    SecurityStatus.ACTIVE,
                )
            )
        )
        uow.commit()
    far = "2026_05_201"

    one = stack.client.post(
        "/api/securities/extend",
        json={"reference_ids": [far], "extension_period": 3650, "interest_rate": "12"},
        headers=stack.auth(),
    )
    many = extend(stack, [far, A], interest_rate="12", extension_period=3650)
    patch = stack.client.patch(
        f"/api/securities/{far}", json={"due_period": 999}, headers={**stack.auth(), **v(1)}
    )

    assert (one.status_code, many.status_code, patch.status_code) == (422, 422, 422)


def test_a_security_staged_without_the_write_lock_never_lowers_the_counter_below_a_deleted_id(
    stack, monkeypatch
):
    """S3, the approval's path: `ApproveReport` stages a CREATE security on its own unit of work, with
    no write lock of its own. A DELETE that commits while it walks holds 004 in the counter; the
    stage may not set the counter back below it."""
    from loan_manager.infrastructure.repositories import sqlalchemy_meta_repo

    _lagging_ledger(stack, {A, B, D})
    reached, release = threading.Event(), threading.Event()
    _pause_after(
        monkeypatch,
        sqlalchemy_meta_repo.SqlAlchemySecurityMetaRepository,
        "get_last_order",
        "stager",
        reached,
        release,
        wait=3,
    )

    def stage_one() -> None:
        with stack.container.get_uow() as uow:
            _create_use_case(stack).stage(uow, SecurityCreateDTO(**new_security()))
            uow.commit()

    stager = threading.Thread(target=stage_one, name="stager")
    stager.start()
    assert reached.wait(10)
    DeleteSecurity(stack.container.get_uow).execute(D, 1, allow_pending=True)  # commits at once
    release.set()
    stager.join(30)

    minted = str(_create_use_case(stack).execute(SecurityCreateDTO(**new_security())).reference_id)
    assert minted != D and minted > D
