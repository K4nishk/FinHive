"""Wave 4, lane DEL: a report's clock, the owner's delete and the expiry purge (Q117 to Q123).

Through the real Container, the real use cases and the real routes on a throwaway ledger (the
harness of `test_api_approval_actions.py`). The clock is injected everywhere: nothing sleeps.

- Each status starts its own clock in the shared repository layer, so the desktop (which calls
  the use cases directly) and the web (the routes) get the same one (Q121).
- `DELETE /api/reports/{id}`: the owner only, a decided report only, If-Match, the securities left as
  they are, one log line with no name and no amount (Q117 to Q119; OWASP A01, A09).
- The purge: at start-up, then on a timer; a purge and a decision on the same report never both
  win (A04).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from loan_manager.api import lifecycle
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.dtos.report_dto import GenerateReportDTO, ReportRecordDTO
from loan_manager.application.event_bus import EventBus
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.application.interfaces.identity import Role
from loan_manager.application.use_cases.reports.approve_report import ApproveReport
from loan_manager.application.use_cases.reports.decline_report import DeclineReport
from loan_manager.application.use_cases.reports.generate_report import GenerateReport
from loan_manager.application.use_cases.reports.get_recent_approved_reports import (
    GetRecentlyApprovedReports,
)
from loan_manager.application.use_cases.reports.purge_expired_reports import (
    PurgeExpiredReports,
    purge_expired_reports,
)
from loan_manager.application.use_cases.reports.undo_approved_report import (
    UndoApprovedReport,
)
from loan_manager.application.use_cases.reports.update_report_records import (
    RecordChange,
    UpdateReportRecords,
)
from loan_manager.domain.entities.report import Report
from loan_manager.domain.repositories.report_repository import ReportGoneError
from loan_manager.domain.value_objects.report_id import ReportId
from loan_manager.domain.value_objects.status import (
    CalculationMode,
    ExtensionPeriodUnit,
    ReportActor,
    ReportStatus,
)
from loan_manager.infrastructure.database.models import ReportModel, ReportRecordModel
from loan_manager.infrastructure.repositories.sqlalchemy_report_repo import (
    SqlAlchemyReportRepository,
)

from . import test_api_approval_actions as base
from .test_api_approval_actions import (
    AMOUNT,
    DEPOSITOR,
    GROUP,
    NAME,
    REF_A,
    REF_B,
    TODAY,
    act,
    add_report,
    add_securities,
    report,
    security,
)

stack = base.stack  # the fixture of the approval tests: same ledger, same three sign-ins

UTC = timezone.utc
NOW = datetime(2026, 8, 31, 10, 0, tzinfo=UTC)  # a month end: + 6 months clamps to 28 Feb
LATER = datetime(2026, 9, 2, 8, 15, tzinfo=UTC)
SIX_MONTHS_AFTER_NOW = datetime(2027, 2, 28, 10, 0, tzinfo=UTC)
NAMES = (NAME, DEPOSITOR, GROUP, str(AMOUNT), "7,654,321", "300.00", "150.00")


@pytest.fixture
def clocked(stack):
    stack.container.clock = FixedClock(TODAY, now=NOW)
    return stack


def at(stack, moment: datetime) -> None:
    stack.container.clock = FixedClock(moment.date(), now=moment)


def stored(stack, rid: str) -> Report | None:
    return report(stack, rid)


def set_expiry(stack, rid: str, moment: datetime) -> None:
    """Move a report's clock (a stand-in for "time passed"), as the ledger keeps it."""
    with stack.container.get_uow() as uow:
        uow.session.query(ReportModel).filter(ReportModel.report_id == rid).update(
            {"expires_at": moment.astimezone(UTC).replace(tzinfo=None)},
            synchronize_session=False,
        )
        uow.commit()


def record_count(stack, rid: str) -> int:
    with stack.container.get_uow() as uow:
        return uow.session.query(ReportRecordModel).filter_by(report_id=rid).count()


def delete(stack, rid, *, role=Role.OWNER, version="current"):
    headers = dict(stack.auth(role)) if role else {}
    if version == "current":
        version = base.etag(stack, rid)
    if version is not None:
        headers["If-Match"] = version
    return stack.client.delete(f"/api/reports/{rid}", headers=headers)


def decided(stack, status: ReportStatus) -> str:
    """A report in `status`, reached through the owner's real actions."""
    add_securities(stack, REF_A)
    rid = add_report(stack)
    if status is ReportStatus.APPROVED:
        assert act(stack, rid, "approve").status_code == 200
    elif status is ReportStatus.DECLINED:
        assert act(stack, rid, "reject").status_code == 200
    elif status is ReportStatus.REVERTED:
        assert act(stack, rid, "approve").status_code == 200
        assert act(stack, rid, "revert").status_code == 200
    return rid


def generate(stack, clock) -> str:
    """A pending report through `GenerateReport`, the one path every report maker takes."""
    record = ReportRecordDTO.model_validate(
        base._record("RPT_X", REF_A, CalculationMode.MONTHLY), from_attributes=True
    )
    dto = GenerateReportDTO(mode=CalculationMode.MONTHLY, records=[record], actor=ReportActor.FORM)
    return GenerateReport(stack.container.get_uow, EventBus(), clock=clock).execute(dto).report_id


# ---- the clock of each status (Q121) ---------------------------------------------------


def test_a_new_report_expires_three_calendar_months_after_it_was_made(stack):
    add_securities(stack, REF_A)
    made = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)

    rid = generate(stack, FixedClock(made.date(), now=made))

    found = stored(stack, rid)
    assert found.expires_at == datetime(2027, 2, 28, 18, 0, tzinfo=UTC)  # clamped to Feb's end
    assert found.decided_at is None


THREE_MONTHS_AFTER_NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/api/reports",
            {
                "mode": "Monthly",
                "interest_rate": "12",
                "commission_rate": "6",
                "extension_period": 3,
                "records": [{"reference_id": REF_A}],
            },
        ),
        ("/api/securities/bulk-delete", {"reference_ids": [REF_A]}),
        (
            "/api/securities/extend",
            {"reference_ids": [REF_A], "extension_period": 2, "interest_rate": "12"},
        ),
        (
            f"/api/securities/{REF_A}/paid-off",
            {"paidoff_date": "2026-08-31", "interest_rate": "12"},
        ),
    ],
    ids=["calculated", "bulk-delete", "extend", "paid-off"],
)
def test_every_report_the_web_makes_takes_the_containers_clock(clocked, path, body):
    """N4: each maker is built with `container.clock`, so a pinned clock pins the expiry too."""
    add_securities(clocked, REF_A)

    answer = clocked.client.post(path, headers=clocked.auth(Role.OWNER), json=body)

    assert answer.status_code in (201, 202), answer.text
    with clocked.container.get_uow() as uow:
        made = uow.session.query(ReportModel.report_id).order_by(ReportModel.id.desc()).first()[0]
    assert stored(clocked, made).expires_at == THREE_MONTHS_AFTER_NOW


def test_every_report_maker_passes_its_clock_on(monkeypatch):
    """N4, the makers the web does not reach here (the import's replacements, the agent's
    proposals, the desktop's calculator and paid-off): each hands `GenerateReport` the clock it
    was given."""
    from loan_manager.application.use_cases.data.import_securities import ImportSecurities
    from loan_manager.application.use_cases.reports import generate_report
    from loan_manager.application.use_cases.reports.generate_calculated_report import (
        GenerateCalculatedReport,
    )
    from loan_manager.application.use_cases.securities.mark_paidoff import MarkPaidOff
    from loan_manager.application.use_cases.securities.propose_bulk_extend import ProposeBulkExtend
    from loan_manager.application.use_cases.securities.propose_security_deletion import (
        ProposeSecurityDeletion,
    )

    given: list[object] = []
    real_init = generate_report.GenerateReport.__init__

    def spy(self, uow_factory, event_bus, clock=None):
        given.append(clock)
        real_init(self, uow_factory, event_bus, clock)

    monkeypatch.setattr(generate_report.GenerateReport, "__init__", spy)
    clock = FixedClock(TODAY, now=NOW)
    bus = EventBus()

    for maker in (
        ProposeSecurityDeletion,
        MarkPaidOff,
        ProposeBulkExtend,
        GenerateCalculatedReport,
    ):
        maker(lambda: None, bus, clock)
    ImportSecurities(lambda: None, object(), clock, event_bus=bus)

    assert given == [clock] * 5


def test_a_maker_that_set_no_clock_still_gets_one_from_the_repository(stack):
    rid = add_report(stack)  # saves a Report with no expires_at, as an old caller would
    found = stored(stack, rid)
    assert found.expires_at is not None
    assert found.expires_at > datetime.now(UTC) + timedelta(days=88)


def test_a_modify_does_not_reset_the_pending_clock(clocked):
    add_securities(clocked, REF_A)
    rid = generate(clocked, FixedClock(NOW.date(), now=NOW))
    first = stored(clocked, rid)
    at(clocked, LATER)

    UpdateReportRecords(clocked.container.get_uow, clocked.container.clock).execute(
        rid,
        [RecordChange(first.records[0].id, 2, ExtensionPeriodUnit.MONTHS, True)],
        first.row_version,
        modified_by="someone",
    )

    after = stored(clocked, rid)
    assert after.records[0].extension_period == 2 and after.row_version > first.row_version
    assert after.expires_at == first.expires_at == datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def test_an_approval_on_the_web_starts_a_six_month_clock_clamped_to_the_month_end(clocked):
    rid = decided(clocked, ReportStatus.APPROVED)

    found = stored(clocked, rid)
    assert (found.decided_at, found.expires_at) == (NOW, SIX_MONTHS_AFTER_NOW)


def test_a_rejection_on_the_web_starts_a_seven_day_clock(clocked):
    rid = decided(clocked, ReportStatus.DECLINED)

    found = stored(clocked, rid)
    assert (found.decided_at, found.expires_at) == (NOW, NOW + timedelta(days=7))


def test_a_revert_on_the_web_starts_a_new_six_month_clock_from_the_revert(clocked):
    add_securities(clocked, REF_A)
    rid = add_report(clocked)
    assert act(clocked, rid, "approve").status_code == 200
    at(clocked, LATER)

    assert act(clocked, rid, "revert").status_code == 200

    found = stored(clocked, rid)
    assert (found.decided_at, found.expires_at) == (LATER, datetime(2027, 3, 2, 8, 15, tzinfo=UTC))


def test_the_desktops_own_approve_reject_and_undo_calls_set_the_same_clocks(clocked):
    """The desktop builds the use cases exactly so (pending_approval_tab.py): its Decline passes
    no clock, so it counts from the real now."""
    c = clocked.container
    add_securities(clocked, REF_A, REF_B)
    approved, declined = add_report(clocked, refs=(REF_A,)), add_report(clocked, refs=(REF_B,))
    approve = ApproveReport(
        c.get_uow, c.recovery_service, c.backup_service, c.event_bus, clock=c.clock
    )

    assert approve.execute(approved).success
    assert (stored(clocked, approved).decided_at, stored(clocked, approved).expires_at) == (
        NOW,
        SIX_MONTHS_AFTER_NOW,
    )

    start = datetime.now(UTC)
    DeclineReport(c.get_uow, c.event_bus).execute(declined)
    found = stored(clocked, declined)
    assert start <= found.decided_at <= datetime.now(UTC)
    assert found.expires_at == found.decided_at + timedelta(days=7)

    at(clocked, LATER)
    assert UndoApprovedReport(c.get_uow, c.event_bus, clock=c.clock).execute(approved).success
    assert stored(clocked, approved).decided_at == LATER


def test_the_list_and_the_detail_carry_decided_at_and_expires_at_in_utc(clocked):
    rid = decided(clocked, ReportStatus.APPROVED)
    pending = add_report(clocked, refs=(REF_B,))

    detail = clocked.client.get(f"/api/approvals/{rid}", headers=clocked.auth()).json()
    assert detail["decided_at"] == "2026-08-31T10:00:00Z"
    assert detail["expires_at"] == "2027-02-28T10:00:00Z"
    items = {
        item["report_id"]: item
        for item in clocked.client.get(
            "/api/reports?status=all", headers=clocked.auth(Role.VIEWER)
        ).json()["items"]
    }
    assert items[rid]["expires_at"] == "2027-02-28T10:00:00Z"
    assert items[pending]["decided_at"] is None and items[pending]["expires_at"].endswith("Z")
    queue = clocked.client.get("/api/approvals?status=approved", headers=clocked.auth()).json()
    assert queue["items"][0]["decided_at"] == "2026-08-31T10:00:00Z"


# ---- delete (Q117 to Q119) -------------------------------------------------------------


DECIDED = [ReportStatus.APPROVED, ReportStatus.DECLINED, ReportStatus.REVERTED]


@pytest.mark.parametrize("status", DECIDED)
def test_the_owner_deletes_a_decided_report_and_its_records_for_good(clocked, status):
    rid = decided(clocked, status)
    assert record_count(clocked, rid) == 1

    answer = delete(clocked, rid)

    assert answer.status_code == 204 and answer.content == b""
    assert stored(clocked, rid) is None
    assert record_count(clocked, rid) == 0
    assert clocked.client.get(f"/api/approvals/{rid}", headers=clocked.auth()).status_code == 404


@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.VIEWER])
@pytest.mark.parametrize("with_if_match", [True, False])
def test_a_bookkeeper_and_a_viewer_get_403_and_the_report_stays(clocked, role, with_if_match):
    rid = decided(clocked, ReportStatus.APPROVED)
    version = base.etag(clocked, rid) if with_if_match else None

    answer = delete(clocked, rid, role=role, version=version)

    assert answer.status_code == 403  # the server decides, before If-Match is even read
    assert stored(clocked, rid) is not None and record_count(clocked, rid) == 1


def test_no_token_is_401(clocked):
    rid = decided(clocked, ReportStatus.DECLINED)
    assert delete(clocked, rid, role=None, version='"v1"').status_code == 401
    assert stored(clocked, rid) is not None


def test_a_pending_report_is_409_reject_first_and_stays(clocked):
    add_securities(clocked, REF_A)
    rid = add_report(clocked)

    answer = delete(clocked, rid)

    assert answer.status_code == 409
    assert answer.json()["code"] == "reject_first"
    assert stored(clocked, rid).status is ReportStatus.PENDING and record_count(clocked, rid) == 1


def test_an_unknown_report_is_404(clocked):
    assert delete(clocked, "RPT_20991231_999", version='"v1"').status_code == 404


def test_a_stale_if_match_is_409_edit_conflict_and_a_missing_one_428(clocked):
    rid = decided(clocked, ReportStatus.APPROVED)
    current = clocked.client.get(f"/api/approvals/{rid}", headers=clocked.auth()).json()

    stale = delete(clocked, rid, version='"v1"')
    missing = delete(clocked, rid, version=None)

    assert stale.status_code == 409 and stale.json()["code"] == "edit_conflict"
    assert stale.json()["current_version"] == current["row_version"]
    assert missing.status_code == 428
    assert stored(clocked, rid) is not None


def test_deleting_an_approved_report_leaves_the_securities_new_dates_in_place(clocked):
    rid = decided(clocked, ReportStatus.APPROVED)
    moved = security(clocked, REF_A)
    assert (moved.giving_date, moved.due_date) == (date(2026, 4, 1), date(2026, 7, 1))

    assert delete(clocked, rid).status_code == 204

    kept = security(clocked, REF_A)
    assert (kept.giving_date, kept.due_date, kept.status, kept.row_version) == (
        moved.giving_date,
        moved.due_date,
        moved.status,
        moved.row_version,
    )
    # Its Undo is gone too: the desktop's recent-approved list no longer holds it (Q119, Q123).
    recent = GetRecentlyApprovedReports(clocked.container.get_uow).execute()
    assert rid not in {r.report_id for r in recent}


def test_a_delete_writes_one_security_line_with_the_report_and_the_role_and_nothing_else(
    clocked, caplog
):
    rid = decided(clocked, ReportStatus.APPROVED)
    caplog.set_level(logging.DEBUG)
    caplog.clear()

    assert delete(clocked, rid).status_code == 204

    lines = [r.getMessage() for r in caplog.records if "report_deleted" in r.getMessage()]
    assert lines == [f"report_deleted report={rid} role=owner"]
    assert len(caplog.records) > 0  # the scan below is not vacuous
    for secret in NAMES:
        assert secret not in caplog.text, secret
        for record in caplog.records:
            assert secret not in record.getMessage(), secret
            assert secret not in repr(record.args), secret


# ---- the purge (Q121 to Q123) ----------------------------------------------------------


def test_the_purge_deletes_what_has_expired_at_or_before_now_and_keeps_the_rest(clocked):
    add_securities(clocked, REF_A, REF_B)
    gone, edge, kept = (add_report(clocked, refs=(ref,)) for ref in (REF_A, REF_B, REF_B))
    set_expiry(clocked, gone, NOW - timedelta(days=3))
    set_expiry(clocked, edge, NOW)  # "expires_at <= now": the very moment counts
    set_expiry(clocked, kept, NOW + timedelta(seconds=1))
    before = security(clocked, REF_A)

    deleted = PurgeExpiredReports(clocked.container.get_uow, clocked.container.clock).execute()

    assert deleted == [gone, edge]
    assert stored(clocked, gone) is None and stored(clocked, edge) is None
    assert record_count(clocked, gone) == 0
    assert stored(clocked, kept) is not None
    assert security(clocked, REF_A) == before  # a purge never touches a security


def test_the_purge_logs_one_line_per_report_with_no_name_or_amount(clocked, caplog):
    rid = decided(clocked, ReportStatus.APPROVED)
    set_expiry(clocked, rid, NOW - timedelta(minutes=1))
    caplog.set_level(logging.DEBUG)
    caplog.clear()

    PurgeExpiredReports(clocked.container.get_uow, clocked.container.clock).execute()

    assert [r.getMessage() for r in caplog.records if "report_expired" in r.getMessage()] == [
        f"report_expired report={rid}"
    ]
    for secret in NAMES:
        assert secret not in caplog.text, secret
        for record in caplog.records:
            assert secret not in repr(record.args), secret


def test_the_api_purges_at_start_up_before_it_serves(clocked):
    add_securities(clocked, REF_A)
    expired, fresh = add_report(clocked), add_report(clocked)
    set_expiry(clocked, expired, NOW - timedelta(hours=1))
    app = create_app(clocked.container, extra_routers=service_routers(), purge_every=3600)

    with TestClient(app) as client:  # the lifespan runs here
        assert stored(clocked, expired) is None
        assert stored(clocked, fresh) is not None
        answer = client.get(f"/api/approvals/{expired}", headers=clocked.auth())
        assert answer.status_code == 404


def test_an_app_with_no_purge_period_deletes_nothing_at_start_up(clocked):
    rid = add_report(clocked)
    set_expiry(clocked, rid, NOW - timedelta(hours=1))
    with TestClient(create_app(clocked.container, extra_routers=service_routers())):
        assert stored(clocked, rid) is not None


def test_the_desktops_embedded_app_and_the_headless_app_purge_hourly():
    from loan_manager.api import app as api_app

    assert lifecycle.PURGE_EVERY_SECONDS == 3600
    assert api_app.app.state.purge_every == 3600


class _MovingClock:
    """`now` moves on only when the test says so: the timer's injected clock."""

    def __init__(self, now: datetime) -> None:
        self.moment = now

    def today(self) -> date:
        return self.moment.date()

    def now(self) -> datetime:
        return self.moment


class _Stop(Exception):
    pass


def test_the_timer_purges_after_each_tick_on_an_injected_clock(clocked):
    add_securities(clocked, REF_A)
    rid = add_report(clocked)
    set_expiry(clocked, rid, NOW + timedelta(minutes=90))
    clock = _MovingClock(NOW)
    clocked.container.clock = clock
    seen: list[bool] = []

    async def tick() -> None:  # one hour passes, no real waiting
        seen.append(stored(clocked, rid) is not None)
        if len(seen) == 3:
            raise _Stop
        clock.moment += timedelta(hours=1)

    with pytest.raises(_Stop):
        asyncio.run(
            lifecycle.purge_on_timer(lambda: lifecycle.purge_expired(clocked.container), tick)
        )

    # before the first tick, after one hour (60 < 90 minutes), after two hours: gone
    assert seen == [True, True, False]


def test_a_purge_that_fails_logs_the_error_type_only_and_the_timer_goes_on(clocked, caplog):
    def broken(*_a, **_k):
        raise RuntimeError(f"no such security for {NAME}")

    caplog.set_level(logging.DEBUG)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(PurgeExpiredReports, "execute", broken)
        assert lifecycle.purge_expired(clocked.container) == 0

    assert "report expiry purge failed (RuntimeError)" in caplog.text
    assert NAME not in caplog.text


def test_shutdown_waits_for_a_running_purge_before_the_engine_goes(monkeypatch):
    """An app that owns its container (the headless `app`, lane SYNC's) disposes the engine in
    `stop_runtime`. A timer purge still writing then must end first (S2). The stand-in
    `stop_runtime` releases the purge, so a shutdown that does not wait records it first; one
    that waits lets the purge run out its 1 s hold."""
    import threading

    import loan_manager.api.app as app_module

    order: list[str] = []
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def purge(_container) -> int:
        calls.append(1)
        if len(calls) == 1:
            return 0  # the start-up purge
        if len(calls) == 2:  # the first timer purge holds its "transaction"
            order.append("purge-start")
            started.set()
            release.wait(1.0)
            order.append("purge-end")
        return 0

    def stop_runtime(_app, _container) -> None:
        order.append("stop_runtime")
        release.set()

    monkeypatch.setattr(app_module, "start_runtime", lambda _app: object())
    monkeypatch.setattr(app_module, "stop_runtime", stop_runtime)
    monkeypatch.setattr(app_module, "purge_expired", purge)

    with TestClient(create_app(purge_every=0.01)):
        assert started.wait(5.0)

    assert order == ["purge-start", "purge-end", "stop_runtime"]


# ---- the agent's all-time approval rate survives a delete (N2) ---------------------------


def _agent_decisions(stack):
    from loan_manager.infrastructure.database.session import DatabaseSession
    from loan_manager.infrastructure.repositories.sqlalchemy_metrics_store import (
        SqlAlchemyMetricsStore,
    )

    decisions, untracked = SqlAlchemyMetricsStore(DatabaseSession.get_session).proposal_decisions()
    return sorted((d.status.value, d.owner_edited) for d in decisions), untracked


def test_the_agents_approval_rate_is_the_same_after_its_reports_are_deleted(clocked):
    """Agent reports approved, approved after an edit, rejected, reverted and from before edit
    tracking: the owner deletes two, the purge takes the rest. The rate's inputs do not move,
    and a FORM report never counts."""
    refs = ("2026_05_101", "2026_05_102", "2026_05_103", "2026_05_104", "2026_05_105")
    add_securities(clocked, *refs, "2026_05_106")
    rids = [add_report(clocked, refs=(ref,), actor=ReportActor.AGENT) for ref in refs]
    form = add_report(clocked, refs=("2026_05_106",))
    for rid in (rids[0], rids[1], rids[3], rids[4]):
        assert act(clocked, rid, "approve").status_code == 200
    assert act(clocked, rids[2], "reject").status_code == 200
    assert act(clocked, rids[3], "revert").status_code == 200
    assert act(clocked, form, "reject").status_code == 200
    with clocked.container.get_uow() as uow:
        for rid, edited in ((rids[1], True), (rids[4], None)):
            uow.session.query(ReportModel).filter(ReportModel.report_id == rid).update(
                {"owner_edited": edited}, synchronize_session=False
            )
        uow.commit()
    before = _agent_decisions(clocked)
    assert before == (
        [("approved", False), ("approved", False), ("approved", True), ("rejected", None)],
        1,
    )

    for rid in (rids[0], rids[2]):  # the owner deletes two
        answer = clocked.client.delete(
            f"/api/reports/{rid}",
            headers={**clocked.auth(Role.OWNER), "If-Match": base.etag(clocked, rid)},
        )
        assert answer.status_code == 204
    for rid in (rids[1], rids[3], rids[4], form):  # the rest run out of time
        set_expiry(clocked, rid, NOW - timedelta(minutes=1))
    purge_expired_reports(clocked.container.get_uow, clocked.container.clock)

    assert all(stored(clocked, rid) is None for rid in (*rids, form))
    assert _agent_decisions(clocked) == before


def test_a_pending_agent_report_that_expires_counts_as_no_decision(clocked):
    add_securities(clocked, REF_A)
    rid = add_report(clocked, actor=ReportActor.AGENT)
    before = _agent_decisions(clocked)
    set_expiry(clocked, rid, NOW - timedelta(minutes=1))

    purge_expired_reports(clocked.container.get_uow, clocked.container.clock)

    assert stored(clocked, rid) is None
    assert _agent_decisions(clocked) == before == ([], 0)


# ---- a purge and a decision on the same report never both win (A04) ---------------------


def test_an_approval_that_lands_while_the_purge_runs_keeps_the_report_with_a_new_clock(
    clocked, monkeypatch
):
    add_securities(clocked, REF_A)
    rid = add_report(clocked)
    set_expiry(clocked, rid, NOW - timedelta(days=1))  # it is due to go
    listed = SqlAlchemyReportRepository.expired_report_ids

    def approve_in_between(self, now):
        found = listed(self, now)
        assert act(clocked, rid, "approve").status_code == 200  # the owner gets in first
        return found

    monkeypatch.setattr(SqlAlchemyReportRepository, "expired_report_ids", approve_in_between)

    deleted = PurgeExpiredReports(clocked.container.get_uow, clocked.container.clock).execute()

    assert deleted == []
    found = stored(clocked, rid)
    assert found.status is ReportStatus.APPROVED
    assert (found.decided_at, found.expires_at) == (NOW, SIX_MONTHS_AFTER_NOW)


def test_an_approval_that_read_the_report_before_the_purge_deleted_it_writes_nothing(
    clocked, monkeypatch
):
    """The desktop's path (no API claim): the approval reads the pending report, the purge
    deletes it, then the approval writes. The report is gone, so the whole approval rolls back:
    no security moves."""
    c = clocked.container
    add_securities(clocked, REF_A)
    rid = add_report(clocked)
    set_expiry(clocked, rid, NOW - timedelta(days=1))
    before = security(clocked, REF_A)
    pending = SqlAlchemyReportRepository.get_all_pending
    fired = []

    def purge_in_between(self):
        if not fired:
            fired.append(PurgeExpiredReports(c.get_uow, c.clock).execute())
        return pending(self)

    monkeypatch.setattr(SqlAlchemyReportRepository, "get_all_pending", purge_in_between)
    approve = ApproveReport(
        c.get_uow, c.recovery_service, c.backup_service, c.event_bus, clock=c.clock
    )

    with pytest.raises(ReportGoneError):
        approve.execute(rid)

    assert fired == [[rid]]
    assert stored(clocked, rid) is None
    assert security(clocked, REF_A) == before  # deleted, not half approved
    # Nothing was applied, so no approval is "in progress": the next start must not warn (N1).
    assert not c.recovery_service.exists()


def test_an_approval_on_the_web_after_the_purge_is_404_and_moves_no_security(clocked):
    add_securities(clocked, REF_A)
    rid = add_report(clocked)
    version = base.etag(clocked, rid)
    set_expiry(clocked, rid, NOW - timedelta(days=1))
    before = security(clocked, REF_A)
    PurgeExpiredReports(clocked.container.get_uow, clocked.container.clock).execute()

    answer = act(clocked, rid, "approve", version=version)

    assert answer.status_code == 404
    assert security(clocked, REF_A) == before


def test_a_decision_on_a_report_gone_from_the_ledger_raises_and_names_no_value(clocked):
    with clocked.container.get_uow() as uow, pytest.raises(ReportGoneError) as raised:
        uow.reports.mark_declined("RPT_20991231_999", NOW)
    assert str(raised.value) == "The report is no longer there."


def test_a_report_id_is_a_report_id_never_a_new_one_after_a_delete(clocked):
    """The id counter is not moved back by a delete: a later report gets a new id."""
    add_securities(clocked, REF_A)
    first = generate(clocked, FixedClock(NOW.date(), now=NOW))
    assert act(clocked, first, "reject").status_code == 200
    assert delete(clocked, first).status_code == 204

    second = generate(clocked, FixedClock(NOW.date(), now=NOW))

    assert second != first
    assert ReportId(second)  # a well-formed id
