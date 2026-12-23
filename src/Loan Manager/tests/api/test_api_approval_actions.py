"""Wave 3, lane W-A: approve, reject and revert on /api/approvals/{id} (KCH-122, KCH-180).

Through the real Container and the real use cases on a throwaway ledger. The owner alone may act
(Q19); each action names the report's version in If-Match (Q43); an action that is refused or
stops halfway writes nothing (R3.8); a form report and an agent proposal take the same routes in
every mode (A5).
"""

from __future__ import annotations

import itertools
import logging
import secrets
import threading
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.agent.tools import args as tool_args
from loan_manager.application.agent.tools.propose_tools import build_propose_registry
from loan_manager.application.dtos.report_dto import ReportRecordUpdateDTO
from loan_manager.application.dtos.security_dto import PaidOffRequestDTO
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.get_reports import (
    GetPendingReports,
    UpdateReportRecord,
)
from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff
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
from loan_manager.infrastructure.database.models import ReportModel, SecurityModel
from loan_manager.infrastructure.database.session import DatabaseSession
from loan_manager.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from loan_manager.infrastructure.repositories.sqlalchemy_report_repo import (
    SqlAlchemyReportRepository,
)
from loan_manager.infrastructure.repositories.sqlalchemy_security_repo import (
    SqlAlchemySecurityRepository,
)

NAME = "zorbaxquill"  # fake NPI that must never appear in an error body
DEPOSITOR = "wendelmarsh"
GROUP = "grpvermillion"
AMOUNT = 7654321
TODAY = date(2026, 6, 1)
REF_A, REF_B, REF_C = "2026_05_001", "2026_05_002", "2026_05_003"
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
ACTIONS = ("approve", "reject", "revert")
_SEQ = itertools.count(1)


# ---- fixtures --------------------------------------------------------------------------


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
    s = SimpleNamespace(container=container)
    s.client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s.auth = lambda role=Role.OWNER: {
        "Authorization": f"Bearer {provider.sign_in(EMAILS[role], passwords[role]).access_token}"
    }
    yield s
    container.shutdown()


def make_security(ref: str, *, giving=date(2026, 1, 1), due=date(2026, 4, 1), **over) -> Security:
    fields = dict(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=NAME,
        borrower_group=GROUP,
        depositor_name=DEPOSITOR,
        depositor_group=None,
        amount=Money(AMOUNT),
        giving_date=giving,
        due_period=None,
        due_date=due,
        status=SecurityStatus.OVERDUE,
        is_active=True,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )
    fields.update(over)
    return Security(**fields)


def add_securities(stack, *refs: str, **over) -> None:
    with stack.container.get_uow() as uow:
        for ref in refs:
            uow.securities.add(make_security(ref, **over))
        uow.commit()


def _record(rid: str, ref: str, mode: CalculationMode) -> ReportRecord:
    return ReportRecord(
        id=None,
        report_id=rid,
        reference_id=ref,
        borrower_name=NAME,
        depositor_name=DEPOSITOR,
        depositor_group=None,
        amount=AMOUNT,
        giving_date=date(2026, 1, 1),
        due_date=date(2026, 4, 1),
        extension_period=3,
        extension_period_unit=(
            ExtensionPeriodUnit.DAYS
            if mode is CalculationMode.DAILY
            else ExtensionPeriodUnit.MONTHS
        ),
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


def add_report(
    stack,
    refs=(REF_A,),
    mode=CalculationMode.MONTHLY,
    status=ReportStatus.PENDING,
    actor=ReportActor.FORM,
) -> str:
    rid = f"RPT_20260501_{next(_SEQ):03d}"
    when = datetime(2026, 5, 1)
    with stack.container.get_uow() as uow:
        uow.reports.save(
            Report(
                id=None,
                report_id=ReportId(rid),
                report_mode=mode,
                status=status,
                records=[_record(rid, ref, mode) for ref in refs],
                created_at=when,
                updated_at=when,
                actor=actor,
            )
        )
        uow.commit()
    return rid


def etag(stack, rid: str) -> str:
    return stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).headers["etag"]


def act(stack, rid, action, *, role=Role.OWNER, version="current", json=None):
    """POST an action as `role`, naming the report's current version unless told otherwise."""
    headers = dict(stack.auth(role)) if role else {}
    if version == "current":
        version = etag(stack, rid)
    if version is not None:
        headers["If-Match"] = version
    return stack.client.post(f"/api/approvals/{rid}/{action}", headers=headers, json=json)


def security(stack, ref: str):
    with stack.container.get_uow() as uow:
        return uow.securities.get_by_reference_id(ref)


def report(stack, rid: str):
    with stack.container.get_uow() as uow:
        return uow.reports.get_by_report_id(rid)


def snapshot(stack) -> dict:
    """Every security and report row's content and version, for 'nothing was written'."""
    with stack.container.get_uow() as uow:
        securities = {
            m.reference_id: (m.giving_date, m.due_date, m.status, m.is_active, m.row_version)
            for m in uow.session.query(SecurityModel).all()
        }
        reports = {
            m.report_id: (
                m.status,
                m.row_version,
                len(m.records),
                [r.reference_id for r in m.records],
            )
            for m in uow.session.query(ReportModel).all()
        }
    return {"securities": securities, "reports": reports}


def bump_report(stack, rid: str) -> None:
    """Another writer touches the report (W-C's record edit does this in its own lane)."""
    with stack.container.get_uow() as uow:
        model = uow.session.query(ReportModel).filter(ReportModel.report_id == rid).one()
        model.updated_at = datetime(2026, 5, 2)
        uow.commit()


def agent(stack, tool: str, args) -> str:
    """Let the real PROPOSE tool draft a report; returns its id."""
    before = {d.report_id for d in GetPendingReports(stack.container.get_uow).execute()}
    registry = build_propose_registry(
        stack.container.get_uow,
        stack.container.clock,
        stack.container.event_bus,
        user_request="please do it",
        turn_id="turn-1",
    )
    result = registry.handler(tool)(args)
    assert result["ok"] is True, result
    (new,) = [
        d for d in GetPendingReports(stack.container.get_uow).execute() if d.report_id not in before
    ]
    assert new.actor is ReportActor.AGENT
    return new.report_id


# ---- who may act (Q19) -------------------------------------------------------------------


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.VIEWER])
def test_a_bookkeeper_and_a_viewer_get_403_and_nothing_changes(stack, role, action):
    add_securities(stack, REF_A)
    rid = add_report(
        stack, status=ReportStatus.APPROVED if action == "revert" else ReportStatus.PENDING
    )
    before = snapshot(stack)

    response = act(stack, rid, action, role=role)

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert snapshot(stack) == before


@pytest.mark.parametrize("action", ACTIONS)
def test_no_token_is_401(stack, action):
    add_securities(stack, REF_A)
    rid = add_report(stack)

    response = act(stack, rid, action, role=None)

    assert response.status_code == 401
    assert response.json()["code"] == "invalid_token"


@pytest.mark.parametrize("action", ACTIONS)
def test_the_role_is_checked_before_if_match(stack, action):
    """A viewer with no If-Match is told 403, not 428: it learns nothing about the route."""
    add_securities(stack, REF_A)
    rid = add_report(stack)

    assert act(stack, rid, action, role=Role.VIEWER, version=None).status_code == 403
    assert act(stack, rid, action, role=Role.OWNER, version=None).status_code == 428


def test_every_role_can_still_read_the_approval(stack):
    add_securities(stack, REF_A)
    rid = add_report(stack)
    for role in Role:
        assert (
            stack.client.get(f"/api/approvals/{rid}", headers=stack.auth(role)).status_code == 200
        )


# ---- If-Match (Q43) ------------------------------------------------------------------------


def test_the_report_version_is_in_the_summary_the_detail_and_the_etag(stack):
    add_securities(stack, REF_A)
    rid = add_report(stack)
    bump_report(stack, rid)  # version 2

    listing = stack.client.get("/api/approvals", headers=stack.auth()).json()["items"]
    reports = stack.client.get("/api/reports", headers=stack.auth()).json()["items"]
    detail = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth())

    assert [i["row_version"] for i in listing] == [2]
    assert [i["row_version"] for i in reports] == [2]
    assert detail.json()["row_version"] == 2
    assert detail.headers["etag"] == '"v2"'


@pytest.mark.parametrize("action", ACTIONS)
def test_an_action_with_no_if_match_is_428_and_nothing_changes(stack, action):
    add_securities(stack, REF_A)
    rid = add_report(
        stack, status=ReportStatus.APPROVED if action == "revert" else ReportStatus.PENDING
    )
    before = snapshot(stack)

    response = act(stack, rid, action, version=None)

    assert response.status_code == 428
    assert response.json()["code"] == "if_match_required"
    assert snapshot(stack) == before


@pytest.mark.parametrize("action", ACTIONS)
def test_a_stale_version_is_409_edit_conflict_with_the_current_version_only(stack, action):
    add_securities(stack, REF_A)
    rid = add_report(
        stack, status=ReportStatus.APPROVED if action == "revert" else ReportStatus.PENDING
    )
    seen = etag(stack, rid)
    bump_report(stack, rid)  # the owner's read is now stale
    before = snapshot(stack)

    response = act(stack, rid, action, version=seen)

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "edit_conflict"
    assert body["current_version"] == 2
    assert set(body) == {"type", "title", "status", "code", "detail", "current_version"}
    assert snapshot(stack) == before


def _edit_a_record(stack, rid: str, via: str) -> None:
    """Edit the report's one record through W-C's real record edit: the desktop's use case, or
    the PATCH route. Nothing here touches the parent report's version by hand."""
    rec = report(stack, rid).records[0]
    if via == "desktop":
        UpdateReportRecord(stack.container.get_uow).execute(
            rid, rec.id, ReportRecordUpdateDTO(extension_period=6)
        )
        return
    response = stack.client.patch(
        f"/api/reports/{rid}/records/{rec.id}",
        headers={**stack.auth(), "If-Match": '"v1"'},
        json={"extension_period": 6},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("via", ["desktop", "patch"])
def test_a_record_edit_between_the_owners_read_and_his_approve_gives_409(stack, via):
    """The owner approves what he saw: a record edit (W-C's, not a hand-made bump) raises the
    parent report's version, so an approve that names the old version is refused."""
    add_securities(stack, REF_A)
    rid = add_report(stack)
    seen = etag(stack, rid)
    _edit_a_record(stack, rid, via)
    assert etag(stack, rid) != seen  # the edit itself moved the report's version

    stale = act(stack, rid, "approve", version=seen)

    assert stale.status_code == 409 and stale.json()["code"] == "edit_conflict"
    assert security(stack, REF_A).due_date == date(2026, 4, 1)  # nothing was approved
    fresh = act(stack, rid, "approve")
    assert fresh.status_code == 200  # naming the version he now sees works


def test_a_writer_that_gets_in_after_the_check_is_refused_not_approved_over(stack, monkeypatch):
    """The lost race: the version matches when read, another writer commits before the claim.
    The guarded write refuses it, so the approval does not go on."""
    from loan_manager.infrastructure.database import versioning

    add_securities(stack, REF_A)
    rid = add_report(stack)
    seen = etag(stack, rid)
    real = versioning.compare_and_swap

    def race(session, model, expected, apply):
        bump_report(stack, rid)  # another session commits first
        return real(session, model, expected, apply)

    monkeypatch.setattr(versioning, "compare_and_swap", race)

    response = act(stack, rid, "approve", version=seen)

    assert response.status_code == 409
    assert response.json() == {
        **response.json(),
        "code": "edit_conflict",
        "current_version": 2,
    }
    assert security(stack, REF_A).due_date == date(2026, 4, 1)
    assert report(stack, rid).status is ReportStatus.PENDING


def test_an_unknown_report_is_404_and_a_bad_id_is_422(stack):
    missing = act(stack, "RPT_20260501_999", "approve", version='"v1"')
    malformed = act(stack, "nope", "approve", version='"v1"')

    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    assert malformed.status_code == 422


# ---- approve -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode", [CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH]
)
def test_approving_an_extension_report_moves_the_security_dates(stack, mode):
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B), mode=mode)

    response = act(stack, rid, "approve")

    assert response.status_code == 200
    body = response.json()
    assert body["report_id"] == rid and body["status"] == "approved"
    assert body["overridden"] == {
        "shared_with_pending": [],
        "deleted_reference_ids": [],
        "inactive_reference_ids": [],
        "changed_reference_ids": [],
    }
    for ref in (REF_A, REF_B):
        assert (security(stack, ref).giving_date, security(stack, ref).due_date) == (
            date(2026, 4, 1),
            date(2026, 7, 1),
        )
        assert security(stack, ref).status is SecurityStatus.ACTIVE  # recomputed at TODAY
    assert report(stack, rid).status is ReportStatus.APPROVED


def test_the_response_carries_the_new_version_and_it_is_the_etag(stack):
    add_securities(stack, REF_A)
    rid = add_report(stack)

    response = act(stack, rid, "approve")

    assert response.json()["row_version"] == report(stack, rid).row_version > 1
    assert response.headers["etag"] == f'"v{report(stack, rid).row_version}"'
    assert etag(stack, rid) == response.headers["etag"]


def test_the_api_says_approved_and_the_ledger_stores_approved(stack):
    add_securities(stack, REF_A)
    rid = add_report(stack)
    act(stack, rid, "approve")

    shown = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()

    assert shown["status"] == "approved"
    assert report(stack, rid).status.value == "Approved"


def test_the_body_may_be_left_out_or_empty_and_force_defaults_to_false(stack):
    add_securities(stack, REF_A, REF_B)
    first = add_report(stack, refs=(REF_A,))
    second = add_report(stack, refs=(REF_B,))

    assert act(stack, first, "approve").status_code == 200
    assert act(stack, second, "approve", json={}).status_code == 200


@pytest.mark.parametrize(
    "body", [{"force": "yes"}, {"force": 1}, {"force": True, "extra": 1}, [True]]
)
def test_a_bad_body_is_422_and_nothing_changes(stack, body):
    add_securities(stack, REF_A)
    rid = add_report(stack)
    before = snapshot(stack)

    response = act(stack, rid, "approve", json=body)

    assert response.status_code == 422
    assert snapshot(stack) == before


def test_a_use_case_that_refuses_without_a_reason_is_never_reported_as_approved(stack, monkeypatch):
    """Backstop: success=False with no conflict listed means the report was not approved."""
    from loan_manager.application.dtos.report_dto import ApprovalResultDTO
    from loan_manager.application.use_cases.reports.approve_report import ApproveReport

    add_securities(stack, REF_A)
    rid = add_report(stack)
    monkeypatch.setattr(
        ApproveReport,
        "execute",
        lambda self, report_id, force=False: ApprovalResultDTO(success=False),
    )

    response = act(stack, rid, "approve")

    assert response.status_code == 409 and response.json()["code"] == "not_pending"


def test_a_security_shared_with_another_pending_report_is_409_with_the_conflicts(stack):
    add_securities(stack, REF_A, REF_B)
    mine = add_report(stack, refs=(REF_A, REF_B))
    other = add_report(stack, refs=(REF_A,))
    before = snapshot(stack)

    response = act(stack, mine, "approve")

    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "approval_conflicts"
    assert body["conflicts"] == {
        "shared_with_pending": [{"reference_id": REF_A, "report_ids": [other]}],
        "deleted_reference_ids": [],
        "inactive_reference_ids": [],
        "changed_reference_ids": [],
    }
    for secret in (NAME, DEPOSITOR, GROUP, str(AMOUNT)):
        assert secret not in response.text
    assert snapshot(stack) == before  # not even the version moved


def test_force_approves_past_a_shared_security_and_says_what_it_went_past(stack):
    add_securities(stack, REF_A)
    mine = add_report(stack)
    other = add_report(stack)

    response = act(stack, mine, "approve", json={"force": True})

    assert response.status_code == 200
    assert response.json()["overridden"]["shared_with_pending"] == [
        {"reference_id": REF_A, "report_ids": [other]}
    ]
    assert security(stack, REF_A).due_date == date(2026, 7, 1)
    assert report(stack, other).status is ReportStatus.PENDING  # the other one is left alone


def test_a_deleted_security_is_409_and_force_skips_it(stack):
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B))
    with stack.container.get_uow() as uow:
        uow.securities.delete(REF_B)
        uow.commit()
    before = snapshot(stack)

    refused = act(stack, rid, "approve")
    assert refused.status_code == 409
    assert refused.json()["code"] == "approval_conflicts"
    assert refused.json()["conflicts"]["deleted_reference_ids"] == [REF_B]
    assert snapshot(stack) == before

    forced = act(stack, rid, "approve", json={"force": True})
    assert forced.status_code == 200
    assert forced.json()["overridden"]["deleted_reference_ids"] == [REF_B]
    assert security(stack, REF_A).due_date == date(2026, 7, 1)


def test_an_update_of_a_security_that_was_paid_off_is_409_even_with_force(stack):
    add_securities(stack, REF_A)
    rid = agent(stack, "update_security", tool_args.UpdateSecurity(ref_id=REF_A, amount=111))
    with stack.container.get_uow() as uow:
        uow.securities.set_inactive(REF_A)
        uow.commit()
    before = snapshot(stack)

    response = act(stack, rid, "approve", json={"force": True})

    assert response.status_code == 409
    assert response.json()["code"] == "securities_not_active"
    assert response.json()["conflicts"]["inactive_reference_ids"] == [REF_A]
    assert snapshot(stack) == before


@pytest.mark.parametrize(
    "status", [ReportStatus.APPROVED, ReportStatus.DECLINED, ReportStatus.REVERTED]
)
def test_approving_a_report_that_is_not_pending_is_409_not_pending(stack, status):
    add_securities(stack, REF_A)
    rid = add_report(stack, status=status)
    before = snapshot(stack)

    response = act(stack, rid, "approve")

    assert response.status_code == 409 and response.json()["code"] == "not_pending"
    assert snapshot(stack) == before


def test_approving_twice_never_mints_a_second_security(stack):
    add_securities(stack, REF_C, giving=date(2026, 1, 1))
    rid = agent(
        stack,
        "create_security",
        tool_args.CreateSecurity(
            borrower_name="Fresh Borrower",
            borrower_group=GROUP,
            depositor_name="Fresh Depositor",
            amount=150000,
        ),
    )
    seen = etag(stack, rid)

    first = act(stack, rid, "approve", version=seen)
    second = act(stack, rid, "approve", version=seen)  # a double click: the same stale tag
    third = act(stack, rid, "approve")  # a retry that re-reads

    assert first.status_code == 200
    assert second.status_code == 409 and second.json()["code"] == "edit_conflict"
    assert third.status_code == 409 and third.json()["code"] == "not_pending"
    with stack.container.get_uow() as uow:
        assert (
            len(uow.securities.get_all_active()) == 2
        )  # the seed security and ONE minted security


# ---- agent proposals, every mode ------------------------------------------------------------


def test_an_agent_extend_security_proposal_is_approved_and_reverted(stack):
    add_securities(stack, REF_A)
    rid = agent(stack, "extend_security", tool_args.ExtendSecurity(ref_id=REF_A, months=3, rate=12))

    approved = act(stack, rid, "approve")
    assert approved.status_code == 200
    assert security(stack, REF_A).due_date == date(2026, 7, 1)

    reverted = act(stack, rid, "revert")
    assert reverted.status_code == 200 and reverted.json()["status"] == "reverted"
    assert security(stack, REF_A).due_date == date(2026, 4, 1)


def test_an_agent_overdue_batch_proposal_is_approved_and_reverted(stack):
    add_securities(stack, REF_A, REF_B, due=date(2026, 2, 1))
    rid = agent(
        stack,
        "extend_overdue_batch",
        tool_args.ExtendOverdueBatch(borrower_group=GROUP, months=3, rate=12),
    )
    assert len(report(stack, rid).records) == 2

    assert act(stack, rid, "approve").status_code == 200
    assert {security(stack, r).due_date for r in (REF_A, REF_B)} == {date(2026, 5, 1)}
    assert act(stack, rid, "revert").status_code == 200
    assert {security(stack, r).due_date for r in (REF_A, REF_B)} == {date(2026, 2, 1)}


def test_an_agent_create_proposal_mints_a_security_and_revert_deactivates_it(stack):
    add_securities(stack, REF_C)  # makes GROUP a known group
    rid = agent(
        stack,
        "create_security",
        tool_args.CreateSecurity(
            borrower_name="Fresh Borrower",
            borrower_group=GROUP,
            depositor_name="Fresh Depositor",
            amount=150000,
        ),
    )

    approved = act(stack, rid, "approve")
    assert approved.status_code == 200
    (record,) = report(stack, rid).records
    minted = security(stack, record.reference_id)
    assert minted.is_active and minted.borrower_name == "fresh borrower"

    reverted = act(stack, rid, "revert")
    assert reverted.status_code == 200
    assert security(stack, record.reference_id).is_active is False


def test_an_agent_update_proposal_changes_the_security_and_cannot_be_reverted(stack):
    add_securities(stack, REF_A)
    rid = agent(stack, "update_security", tool_args.UpdateSecurity(ref_id=REF_A, amount=222222))

    assert act(stack, rid, "approve").status_code == 200
    assert int(security(stack, REF_A).amount) == 222222

    refused = act(stack, rid, "revert")
    assert refused.status_code == 409
    assert refused.json()["code"] == "unrecognized_report_mode"
    assert report(stack, rid).status is ReportStatus.APPROVED
    assert int(security(stack, REF_A).amount) == 222222


def test_a_paidoff_report_is_approved_and_archived_and_cannot_be_reverted(stack):
    add_securities(stack, REF_A)
    dto = MarkPaidOff(stack.container.get_uow, stack.container.event_bus).execute(
        REF_A,
        PaidOffRequestDTO(
            paidoff_date=date(2026, 5, 1),
            interest_rate=Decimal("12"),
            commission_rate=Decimal("6"),
            tds_flag=False,
        ),
    )

    assert act(stack, dto.report_id, "approve").status_code == 200
    assert security(stack, REF_A).is_active is False

    refused = act(stack, dto.report_id, "revert")
    assert refused.status_code == 409
    assert refused.json()["code"] == "paidoff_not_undoable"
    assert security(stack, REF_A).is_active is False


# ---- reject ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode", [CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH]
)
def test_rejecting_marks_the_report_rejected_and_leaves_the_securities(stack, mode):
    add_securities(stack, REF_A)
    rid = add_report(stack, mode=mode)
    securities_before = snapshot(stack)["securities"]

    response = act(stack, rid, "reject")

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert snapshot(stack)["securities"] == securities_before
    # Q49: the declined report keeps its calculated rows (its own test is further down).
    assert report(stack, rid).status is ReportStatus.DECLINED  # the stored word stays "Declined"
    shown = stack.client.get(f"/api/approvals/{rid}", headers=stack.auth()).json()
    assert shown["status"] == "rejected"
    assert "Declined" not in response.text


def test_rejecting_an_agent_proposal(stack):
    add_securities(stack, REF_A)
    rid = agent(stack, "update_security", tool_args.UpdateSecurity(ref_id=REF_A, amount=5))

    assert act(stack, rid, "reject").status_code == 200
    assert int(security(stack, REF_A).amount) == AMOUNT


@pytest.mark.parametrize(
    "status", [ReportStatus.APPROVED, ReportStatus.DECLINED, ReportStatus.REVERTED]
)
def test_rejecting_a_report_that_is_not_pending_is_409_and_keeps_its_records(stack, status):
    add_securities(stack, REF_A)
    rid = add_report(stack, status=status)
    before = snapshot(stack)

    response = act(stack, rid, "reject")

    assert response.status_code == 409 and response.json()["code"] == "not_pending"
    assert snapshot(stack) == before
    assert len(report(stack, rid).records) == 1


# ---- revert ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode", [CalculationMode.MONTHLY, CalculationMode.DAILY, CalculationMode.BOTH]
)
def test_reverting_restores_the_dates_the_approval_overwrote(stack, mode):
    add_securities(stack, REF_A)
    rid = add_report(stack, mode=mode)
    assert act(stack, rid, "approve").status_code == 200

    response = act(stack, rid, "revert")

    assert response.status_code == 200
    assert response.json()["status"] == "reverted"
    assert (security(stack, REF_A).giving_date, security(stack, REF_A).due_date) == (
        date(2026, 1, 1),
        date(2026, 4, 1),
    )
    assert report(stack, rid).status is ReportStatus.REVERTED


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (ReportStatus.PENDING, "not_approved"),
        (ReportStatus.DECLINED, "not_approved"),
        (ReportStatus.REVERTED, "not_approved"),
    ],
)
def test_reverting_a_report_that_is_not_approved_is_409_with_its_reason(stack, status, code):
    add_securities(stack, REF_A)
    rid = add_report(stack, status=status)
    before = snapshot(stack)

    response = act(stack, rid, "revert")

    assert response.status_code == 409 and response.json()["code"] == code
    assert snapshot(stack) == before


def test_a_security_edited_after_the_approval_makes_the_revert_409_and_names_the_security(stack):
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B))
    assert act(stack, rid, "approve").status_code == 200
    with stack.container.get_uow() as uow:  # a later edit of one security's dates
        edited = uow.securities.get_by_reference_id(REF_B)
        edited.due_date = date(2026, 9, 9)
        uow.securities.update(edited)
        uow.commit()
    before = snapshot(stack)

    response = act(stack, rid, "revert")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "changed_since_approval"
    assert body["conflicts"]["changed_reference_ids"] == [REF_B]
    for secret in (NAME, DEPOSITOR, GROUP, str(AMOUNT)):
        assert secret not in response.text
    assert snapshot(stack) == before  # the security that did not change was not undone either


# ---- atomic (R3.8) --------------------------------------------------------------------------


def _fail_after(monkeypatch, cls, name):
    """Make `cls.name` do its work and then raise, as a process that stops halfway would."""
    real = getattr(cls, name)

    def broken(self, *a, **k):
        real(self, *a, **k)
        raise RuntimeError("stopped halfway")

    monkeypatch.setattr(cls, name, broken)


def test_an_approval_that_stops_after_the_securities_changed_leaves_no_partial_write(
    stack, monkeypatch
):
    add_securities(stack, REF_A, REF_B)
    rid = add_report(stack, refs=(REF_A, REF_B))
    before = snapshot(stack)
    _fail_after(monkeypatch, SqlAlchemySecurityRepository, "bulk_update_status")

    response = act(stack, rid, "approve")

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert snapshot(stack) == before  # dates, statuses, report status and versions: all as before
    for secret in (NAME, DEPOSITOR, str(AMOUNT), "stopped halfway"):
        assert secret not in response.text


def test_a_create_approval_that_stops_after_minting_leaves_no_security(stack, monkeypatch):
    add_securities(stack, REF_C)
    rid = agent(
        stack,
        "create_security",
        tool_args.CreateSecurity(
            borrower_name="Fresh Borrower",
            borrower_group=GROUP,
            depositor_name="Fresh Depositor",
            amount=150000,
        ),
    )
    before = snapshot(stack)
    _fail_after(monkeypatch, SqlAlchemyReportRepository, "mark_approved")

    response = act(stack, rid, "approve")

    assert response.status_code == 500
    assert snapshot(stack) == before  # no minted security, no reference id on the record
    assert report(stack, rid).records[0].reference_id is None


def test_a_rejection_that_stops_halfway_leaves_the_report_pending(stack, monkeypatch):
    add_securities(stack, REF_A)
    rid = add_report(stack)
    before = snapshot(stack)
    _fail_after(monkeypatch, SqlAlchemyReportRepository, "mark_declined")

    response = act(stack, rid, "reject")

    assert response.status_code == 500
    assert snapshot(stack) == before
    assert report(stack, rid).status is ReportStatus.PENDING
    assert len(report(stack, rid).records) == 1


def test_a_revert_that_stops_after_the_dates_went_back_leaves_them_approved(stack, monkeypatch):
    add_securities(stack, REF_A)
    rid = add_report(stack)
    assert act(stack, rid, "approve").status_code == 200
    before = snapshot(stack)
    _fail_after(monkeypatch, SqlAlchemyReportRepository, "mark_reverted")

    response = act(stack, rid, "revert")

    assert response.status_code == 500
    assert snapshot(stack) == before
    assert security(stack, REF_A).due_date == date(2026, 7, 1)


# ---- the contract ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ACTIONS)
def test_each_action_documents_its_errors_and_the_etag(stack, action):
    doc = stack.client.get("/api/openapi.json").json()
    operation = doc["paths"][f"/api/approvals/{{report_id}}/{action}"]["post"]

    assert {"200", "401", "403", "404", "409", "428"} <= set(operation["responses"])
    assert "ETag" in operation["responses"]["200"]["headers"]
    names = [p["name"] for p in operation["parameters"]]
    assert "If-Match" in names or "if-match" in [n.lower() for n in names]
    conflict = (
        operation["responses"]["409"]["content"]["application/problem+json"]
        if ("application/problem+json" in operation["responses"]["409"].get("content", {}))
        else operation["responses"]["409"]["content"]["application/json"]
    )
    assert conflict["schema"] == {"$ref": "#/components/schemas/ApprovalProblem"}


def test_the_detail_documents_its_etag(stack):
    doc = stack.client.get("/api/openapi.json").json()
    ok = doc["paths"]["/api/approvals/{report_id}"]["get"]["responses"]["200"]

    assert "ETag" in ok["headers"]


# ---- review fix cycle (afdda98) -------------------------------------------------------------


def _create_proposal(stack) -> str:
    return agent(
        stack,
        "create_security",
        tool_args.CreateSecurity(
            borrower_name="Fresh Borrower",
            borrower_group=GROUP,
            depositor_name="Fresh Depositor",
            amount=150000,
        ),
    )


def _wait_for(event: threading.Event) -> None:
    assert event.wait(10), "a thread never got to the point the test holds it at"


def test_no_action_puts_a_name_a_group_or_an_amount_in_a_log_or_a_body(
    stack, monkeypatch, caplog
):
    """S1: the raw server-log scan. Every refusal, every success and a 500 on each of the three
    actions, then the log records, the log file, the recovery marker and every body are
    searched for the fake names, group and amount."""
    caplog.set_level(logging.DEBUG)
    bodies: list[str] = []

    def keep(response):
        bodies.append(response.text)
        return response

    add_securities(stack, REF_A, REF_B)
    mine = add_report(stack, refs=(REF_A, REF_B))
    other = add_report(stack, refs=(REF_A,))
    keep(act(stack, mine, "approve", role=Role.VIEWER))  # 403
    keep(act(stack, mine, "approve", role=None))  # 401
    keep(act(stack, mine, "approve", version=None))  # 428
    keep(act(stack, mine, "approve", version='"v99"'))  # stale 409
    keep(act(stack, mine, "approve"))  # approval_conflicts 409
    keep(act(stack, mine, "approve", json={"force": True}))  # 200 past the shared security
    keep(act(stack, mine, "revert"))  # 200
    keep(act(stack, mine, "revert"))  # not_approved 409
    keep(act(stack, other, "reject"))  # 200
    keep(act(stack, other, "reject"))  # not_pending 409
    keep(act(stack, other, "approve"))  # not_pending 409
    keep(act(stack, other, "revert", version='"v99"'))  # stale 409
    upd = agent(stack, "update_security", tool_args.UpdateSecurity(ref_id=REF_B, amount=111))
    with stack.container.get_uow() as uow:
        uow.securities.set_inactive(REF_B)
        uow.commit()
    keep(act(stack, upd, "approve", json={"force": True}))  # securities_not_active 409

    def boom(self, *a, **k):
        raise RuntimeError(f"{NAME} owes {AMOUNT} in {GROUP} to {DEPOSITOR}")

    pending = {
        "approve": (SqlAlchemySecurityRepository, "bulk_update_dates"),
        "reject": (SqlAlchemyReportRepository, "mark_declined"),
        "revert": (SqlAlchemyReportRepository, "mark_reverted"),
    }
    for action, (cls, method) in pending.items():  # a 500 whose message holds the secrets
        add_securities(stack, f"2026_06_{len(bodies):03d}")
        rid = add_report(stack, refs=(f"2026_06_{len(bodies):03d}",))
        if action == "revert":
            assert act(stack, rid, "approve").status_code == 200
        with monkeypatch.context() as patched:
            patched.setattr(cls, method, boom)
            assert keep(act(stack, rid, action)).status_code == 500

    secrets_ = (NAME, DEPOSITOR, GROUP, str(AMOUNT), "7,654,321", "76,54,321")
    log_file = config.LOG_FILE.read_text() if config.LOG_FILE.exists() else ""
    marker = config.RECOVERY_FILE.read_text() if config.RECOVERY_FILE.exists() else ""
    assert len(caplog.records) > 0  # the scan is not vacuous
    for secret in secrets_:
        assert secret not in caplog.text, ("log records", secret)
        assert secret not in log_file, ("log file", secret)
        assert secret not in marker, ("recovery marker", secret)
        for body in bodies:
            assert secret not in body, ("response body", secret)


def test_a_rejected_report_keeps_its_rows_and_no_action_can_touch_it_again(stack):
    """S3 (Q49): rejecting leaves the calculated rows readable; approve, reject and revert of
    that report are all 409 and write nothing."""
    add_securities(stack, REF_A)
    rid = add_report(stack, refs=(REF_A, REF_B))
    assert act(stack, rid, "reject").status_code == 200

    def rows() -> list[str]:
        response = stack.client.get(f"/api/reports/{rid}/records", headers=stack.auth())
        assert response.status_code == 200
        return [r["reference_id"] for r in response.json()["items"]]

    assert rows() == [REF_A, REF_B]
    before = snapshot(stack)
    for action, code, body in (
        ("approve", "not_pending", None),
        ("approve", "not_pending", {"force": True}),
        ("reject", "not_pending", None),
        ("revert", "not_approved", None),
    ):
        response = act(stack, rid, action, json=body)
        assert (response.status_code, response.json()["code"]) == (409, code), (action, body)
    assert snapshot(stack) == before
    assert rows() == [REF_A, REF_B]


def test_the_reject_text_says_the_report_keeps_its_rows(stack):
    doc = stack.client.get("/api/openapi.json").json()
    text = doc["paths"]["/api/approvals/{report_id}/reject"]["post"]["description"]

    assert "values go" not in text and "keeps its rows" in text


@pytest.mark.parametrize("mode", [CalculationMode.CREATE, CalculationMode.PAIDOFF])
def test_rejecting_a_create_or_a_paidoff_report_leaves_the_securities_and_keeps_the_rows(
    stack, mode
):
    """N3: every mode the queue holds, not only the three form modes and an agent update."""
    add_securities(stack, REF_A, REF_C)
    rid = _create_proposal(stack) if mode is CalculationMode.CREATE else add_report(
        stack, mode=mode
    )
    securities_before = snapshot(stack)["securities"]

    response = act(stack, rid, "reject")

    assert response.status_code == 200 and response.json()["status"] == "rejected"
    assert snapshot(stack)["securities"] == securities_before  # no security minted, none paid off
    assert len(report(stack, rid).records) == 1
    again = act(stack, rid, "approve", json={"force": True})
    assert (again.status_code, again.json()["code"]) == (409, "not_pending")
    assert snapshot(stack)["securities"] == securities_before


@pytest.mark.parametrize("action", ACTIONS)
def test_a_refused_guard_hands_its_unit_of_work_back(stack, monkeypatch, action):
    """N2: every unit of work the route opens is closed, also when the guard refuses (a stale
    version, a report that is not pending, one that is not there)."""
    add_securities(stack, REF_A)
    rid = add_report(stack)
    opened, closed = [], []
    real_enter, real_exit = SqlAlchemyUnitOfWork.__enter__, SqlAlchemyUnitOfWork.__exit__

    def enter(self):
        opened.append(self)
        return real_enter(self)

    def leave(self, *exc):
        closed.append(self)
        return real_exit(self, *exc)

    monkeypatch.setattr(SqlAlchemyUnitOfWork, "__enter__", enter)
    monkeypatch.setattr(SqlAlchemyUnitOfWork, "__exit__", leave)

    assert act(stack, rid, action, version='"v99"').status_code == 409  # stale
    assert act(stack, "RPT_20260501_999", action, version='"v1"').status_code == 404
    assert len(opened) >= 2 and {id(u) for u in opened} == {id(u) for u in closed}


def test_the_conflict_list_is_the_one_read_in_the_use_cases_transaction(stack, monkeypatch):
    """N4: the other report that shares the security is named as the use case saw it. It is not
    read again after the transaction, so a decision that lands in between changes nothing."""
    add_securities(stack, REF_A)
    mine = add_report(stack)
    other = add_report(stack)
    real = ApproveReport.execute

    def execute_then_decide_the_other(self, report_id, force=False):
        result = real(self, report_id, force=force)
        with stack.container.get_uow() as uow:  # the other report is decided right after
            uow.reports.mark_declined(other)
            uow.commit()
        return result

    monkeypatch.setattr(ApproveReport, "execute", execute_then_decide_the_other)

    response = act(stack, mine, "approve")

    assert response.status_code == 409 and response.json()["code"] == "approval_conflicts"
    assert response.json()["conflicts"]["shared_with_pending"] == [
        {"reference_id": REF_A, "report_ids": [other]}
    ]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_record_edit_that_loses_to_a_decision_in_between_is_409_and_changes_nothing(
    stack, monkeypatch, action
):
    """W-C's record edit read the report as Pending; an approval (or a reject) commits before
    the edit writes. Real threads: the edit is held at its first guarded write until the
    decision has committed. The edit must fail with 409 and leave the record as it was."""
    from loan_manager.infrastructure.database import versioning

    add_securities(stack, REF_A)
    rid = add_report(stack)
    rec = report(stack, rid).records[0]
    reached, decided = threading.Event(), threading.Event()
    real = versioning.compare_and_swap

    def held(session, model, expected, apply):
        # Before the decision starts, the only writer is the edit (its route runs in a worker
        # thread of its own): hold its first guarded write.
        if not decided.is_set() and not reached.is_set():
            reached.set()
            _wait_for(decided)
        return real(session, model, expected, apply)

    monkeypatch.setattr(versioning, "compare_and_swap", held)
    out: dict[str, object] = {}

    def edit() -> None:
        out["response"] = stack.client.patch(
            f"/api/reports/{rid}/records/{rec.id}",
            headers={**stack.auth(), "If-Match": '"v1"'},
            json={"extension_period": 6},
        )

    thread = threading.Thread(target=edit)
    thread.start()
    try:
        _wait_for(reached)
        decision = act(stack, rid, action)
        assert decision.status_code == 200
        after_decision = snapshot(stack)
    finally:
        decided.set()
        thread.join(30)
    assert not thread.is_alive()

    edited = out["response"]
    assert edited.status_code == 409, edited.text
    assert edited.json()["code"] == "edit_conflict"
    assert snapshot(stack) == after_decision  # the edit changed no report, no security, no version
    kept = report(stack, rid).records[0]
    assert (kept.extension_period, kept.interest_amount) == (3, rec.interest_amount)
    assert kept.post_extension_due_date == rec.post_extension_due_date
    with stack.container.get_uow() as uow:
        from loan_manager.infrastructure.database.models import ReportRecordModel

        stored = uow.session.query(ReportRecordModel).filter_by(id=rec.id).one()
        assert stored.row_version == 1  # the record's own version did not move either
