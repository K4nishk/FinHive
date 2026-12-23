"""Wave 3, lane W-C: the calculator and the report writes.

POST /api/calculations (R5.3), POST /api/reports (R5.4, R5.5), PATCH
/api/reports/{id}/records/{record_id} (R5.7, with If-Match), and the R2 debt: GET /api/reports
lists every status when asked, and a declined report keeps its records. Through the real
Container on a throwaway ledger. Roles: owner and bookkeeper write, a viewer gets 403.
"""

from __future__ import annotations

import re
import secrets
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loan_manager import config
from loan_manager.api.app import create_app, service_routers
from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.application.use_cases.reports.decline_report import DeclineReport
from loan_manager.container import Container
from loan_manager.domain.entities.security import Security
from loan_manager.domain.value_objects.money import Money
from loan_manager.domain.value_objects.reference_id import ReferenceId
from loan_manager.domain.value_objects.status import SecurityStatus
from loan_manager.infrastructure.database.models import ReportModel, ReportRecordModel
from loan_manager.infrastructure.database.session import DatabaseSession

from tests.postgres_support import ledger_rows

NAME = "zorbaxquill"  # fake NPI: must never appear in an error body
OTHER = "perwinkle"
DEPOSITOR = "wendelmarsh"
REF1, REF2, REF3 = "2026_05_001", "2026_05_002", "2026_05_003"
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
WRITERS = [Role.OWNER, Role.BOOKKEEPER]
ID_PATTERN = re.compile(r"^RPT_\d{8}_\d{3}$")


def _security(ref: str, amount: int, borrower: str = NAME, active: bool = True) -> Security:
    now = datetime(2026, 5, 1)
    return Security(
        id=None,
        reference_id=ReferenceId(ref),
        borrower_name=borrower,
        borrower_group="grpvermillion",
        depositor_name=DEPOSITOR,
        depositor_group="grpdepositors",
        amount=Money(amount),
        giving_date=date(2026, 1, 1),
        due_period=None,
        due_date=date(2026, 8, 1),
        status=SecurityStatus.ACTIVE,
        is_active=active,
        created_at=now,
        updated_at=now,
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
        uow.securities.add(_security(REF1, 1_000_000))
        uow.securities.add(_security(REF2, 2_000_000, borrower=OTHER))
        uow.securities.add(_security(REF3, 500_000, active=False))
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


def calc_body(**kw) -> dict:
    body = {"mode": "Monthly", "interest_rate": "12", "commission_rate": "6", "extension_period": 3}
    body.update(kw)
    return body


def report_body(refs=(REF1, REF2), **kw) -> dict:
    body = calc_body(records=[{"reference_id": r} for r in refs])
    body.update(kw)
    return body


def calc(stack, body, role=Role.OWNER):
    return stack.client.post("/api/calculations", json=body, headers=stack.auth(role))


def generate(stack, body=None, role=Role.OWNER):
    return stack.client.post("/api/reports", json=body or report_body(), headers=stack.auth(role))


def dump(stack) -> list[tuple]:
    return ledger_rows(DatabaseSession.get_engine())


def records_of(stack, rid):
    return stack.client.get(f"/api/reports/{rid}/records", headers=stack.auth()).json()["items"]


# ---- POST /api/calculations ------------------------------------------------------------


def test_monthly_calculation_gives_lines_and_totals_for_the_active_securities(stack):
    r = calc(stack, calc_body())
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "Monthly"
    lines = {line["reference_id"]: line for line in body["lines"]}
    assert set(lines) == {REF1, REF2}  # the inactive security is left out
    one = lines[REF1]
    assert Decimal(one["interest_amount"]) == Decimal("30000.00")  # 1,000,000 x 12% x 3 / 1200
    assert Decimal(one["commission_amount"]) == Decimal("15000.00")
    assert one["extension_period_unit"] == "months"
    assert one["post_extension_due_date"] == "2026-11-01"
    totals = body["totals"]
    assert totals["amount"] == 3_000_000
    assert Decimal(totals["interest"]) == Decimal("90000.00")
    assert Decimal(totals["commission"]) == Decimal("45000.00")
    assert Decimal(totals["tds"]) == Decimal("0.00")


def test_daily_calculation_uses_days_whatever_unit_is_sent(stack):
    body = calc(
        stack, calc_body(mode="Daily", extension_period=30, extension_period_unit="months")
    ).json()
    one = next(x for x in body["lines"] if x["reference_id"] == REF1)
    assert one["extension_period_unit"] == "days"
    assert Decimal(one["interest_amount"]) == Decimal("10000.00")  # 30 days / 36000 (Q187)
    assert one["post_extension_due_date"] == "2026-08-31"


def test_both_mode_needs_a_unit_and_takes_a_unit_per_row(stack):
    assert calc(stack, calc_body(mode="Both")).status_code == 422
    body = calc(
        stack,
        calc_body(
            mode="Both",
            extension_period_unit="months",
            overrides=[
                {"reference_id": REF2, "extension_period_unit": "days", "extension_period": 30}
            ],
        ),
    ).json()
    lines = {x["reference_id"]: x for x in body["lines"]}
    assert lines[REF1]["extension_period_unit"] == "months"
    assert lines[REF2]["extension_period_unit"] == "days"
    assert lines[REF2]["extension_period"] == 30
    assert lines[REF1]["extension_period"] == 3


def test_a_row_override_changes_only_that_row_and_the_totals_follow(stack):
    body = calc(
        stack,
        calc_body(
            tds_flag=False,
            overrides=[
                {
                    "reference_id": REF2,
                    "interest_rate": "24",
                    "commission_rate": "0",
                    "tds_flag": True,
                }
            ],
        ),
    ).json()
    lines = {x["reference_id"]: x for x in body["lines"]}
    assert Decimal(lines[REF1]["interest_amount"]) == Decimal("30000.00")
    assert lines[REF1]["tds_flag"] is False
    assert Decimal(lines[REF2]["interest_amount"]) == Decimal(
        "120000.00"
    )  # 2,000,000 x 24% x 3 / 1200
    assert Decimal(lines[REF2]["tds_amount"]) == Decimal("12000.00")
    assert Decimal(lines[REF2]["chq_amount"]) == Decimal("108000.00")
    assert Decimal(lines[REF2]["commission_amount"]) == Decimal("0.00")
    assert Decimal(body["totals"]["interest"]) == Decimal("150000.00")
    assert Decimal(body["totals"]["tds"]) == Decimal("12000.00")


def test_a_filter_in_the_body_picks_the_securities(stack):
    body = calc(stack, calc_body(filters={"borrower_name": OTHER})).json()
    assert [x["reference_id"] for x in body["lines"]] == [REF2]
    assert body["totals"]["amount"] == 2_000_000


def test_a_calculation_writes_nothing_the_ledger_is_unchanged(stack):
    headers = stack.auth()  # signing in writes a token; do it before the first dump
    before = dump(stack)
    r = stack.client.post(
        "/api/calculations",
        json=calc_body(overrides=[{"reference_id": REF1, "interest_rate": "9"}]),
        headers=headers,
    )
    assert r.status_code == 200
    assert dump(stack) == before


@pytest.mark.parametrize("role", list(Role))
def test_every_signed_in_role_may_calculate(stack, role):
    assert calc(stack, calc_body(), role).status_code == 200


def test_calculating_with_no_token_is_401(stack):
    r = stack.client.post("/api/calculations", json=calc_body())
    assert r.status_code == 401 and r.json()["code"] == "invalid_token"


@pytest.mark.parametrize(
    "patch",
    [
        {"mode": "Paidoff"},
        {"mode": "monthly"},
        {"interest_rate": "101"},
        {"interest_rate": "-1"},
        {"interest_rate": "2.255"},  # the ledger keeps two decimals: refused, not rounded
        {"commission_rate": "1.1234"},
        {"commission_rate": "abc"},
        {"extension_period": 0},
        {"extension_period": 1000},
        {"surprise": 1},
        {"filters": {"surprise": "x"}},
        {"overrides": [{"reference_id": "../x"}]},
        {"overrides": [{"reference_id": REF1}, {"reference_id": REF1}]},
        {"overrides": [{"reference_id": REF1, "extension_period_unit": "days"}]},  # Monthly mode
    ],
)
def test_a_bad_calculation_request_is_422_without_echoing_it(stack, patch):
    r = calc(stack, {**calc_body(), **patch})
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert "abc" not in r.text


def test_two_decimal_rates_are_calculated_and_the_amounts_use_exactly_those_rates(stack):
    r = calc(stack, calc_body(interest_rate="2.25", commission_rate="0.5"))
    assert r.status_code == 200
    line = r.json()["lines"][0]
    assert (line["interest_rate"], line["commission_rate"]) == ("2.25", "0.5")


# ---- POST /api/reports -----------------------------------------------------------------


@pytest.mark.parametrize("patch", [{"interest_rate": "2.2575"}, {"commission_rate": "1.1234"}])
def test_generating_with_a_third_decimal_is_422_and_stores_nothing(stack, patch):
    """The report row keeps NUMERIC(5, 2): a rate the row cannot hold is refused, never rounded."""
    r = generate(stack, report_body(**patch))
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert stack.client.get("/api/reports", headers=stack.auth()).json()["items"] == []


def test_each_rows_original_rates_are_the_two_decimal_pair_it_was_made_with(stack):
    """Migration 0012 (Q131) writes a row's originals from its own rates, so RATE's two-decimal
    rule holds for them too: the pair sent is kept exactly, a row override included."""
    r = generate(
        stack,
        report_body(
            interest_rate="2.25",
            commission_rate="0.75",
            records=[
                {"reference_id": REF1},
                {"reference_id": REF2, "interest_rate": "13.05", "commission_rate": "0.5"},
            ],
        ),
    )
    assert r.status_code == 201, r.text
    rows = sorted(records_of(stack, r.json()["report_id"]), key=lambda x: x["reference_id"])
    assert [(x["original_interest_rate"], x["original_commission_rate"]) for x in rows] == [
        ("2.25", "0.75"),
        ("13.05", "0.50"),
    ]


@pytest.mark.parametrize("patch", [{"interest_rate": "13.055"}, {"commission_rate": "0.125"}])
def test_a_row_override_with_a_third_decimal_is_422_and_stores_no_original(stack, patch):
    rows = [{"reference_id": REF1}, {"reference_id": REF2, **patch}]
    r = generate(stack, report_body(records=rows))
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert stack.client.get("/api/reports", headers=stack.auth()).json()["items"] == []


def test_generate_makes_a_pending_report_with_an_rpt_id_and_a_location(stack):
    r = generate(stack)
    assert r.status_code == 201
    rid = r.json()["report_id"]
    assert ID_PATTERN.match(rid) and rid.startswith("RPT_" + datetime.now().strftime("%Y%m%d"))
    assert set(r.json()) == {"report_id"}
    assert r.headers["location"] == f"/api/approvals/{rid}"
    listed = stack.client.get("/api/reports", headers=stack.auth()).json()["items"]
    assert [(i["report_id"], i["status"], i["actor"], i["record_count"]) for i in listed] == [
        (rid, "pending", "FORM", 2)
    ]


def test_the_second_report_of_the_day_is_numbered_next(stack):
    first = generate(stack).json()["report_id"]
    second = generate(stack).json()["report_id"]
    assert first.endswith("_001") and second.endswith("_002")


def test_the_report_records_hold_the_servers_amounts_not_the_clients(stack):
    r = generate(
        stack,
        report_body(
            tds_flag=True,
            records=[{"reference_id": REF1}, {"reference_id": REF2, "interest_rate": "24"}],
        ),
    )
    rid = r.json()["report_id"]
    rows = {x["reference_id"]: x for x in records_of(stack, rid)}
    assert Decimal(rows[REF1]["interest_amount"]) == Decimal("30000.00")
    assert Decimal(rows[REF1]["tds_amount"]) == Decimal("3000.00")
    assert Decimal(rows[REF1]["chq_amount"]) == Decimal("27000.00")
    assert Decimal(rows[REF2]["interest_amount"]) == Decimal("120000.00")
    assert rows[REF1]["extension_period"] == 3 and rows[REF1]["extension_period_unit"] == "months"
    assert rows[REF1]["post_extension_due_date"] == "2026-11-01"
    assert rows[REF1]["depositor_group"] == "grpdepositors"
    assert rows[REF1]["row_version"] == 1
    # the report's mode is what was asked for
    assert (
        stack.client.get("/api/reports", headers=stack.auth()).json()["items"][0]["mode"]
        == "Monthly"
    )


def test_a_client_cannot_send_its_own_amounts(stack):
    body = report_body()
    body["records"][0]["interest_amount"] = "1.00"
    r = generate(stack, body)
    assert r.status_code == 422
    assert stack.client.get("/api/reports", headers=stack.auth()).json()["items"] == []


@pytest.mark.parametrize("role", WRITERS)
def test_owner_and_bookkeeper_may_generate(stack, role):
    assert generate(stack, role=role).status_code == 201


def test_a_viewer_cannot_generate_and_nothing_is_stored(stack):
    r = generate(stack, role=Role.VIEWER)
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert stack.client.get("/api/reports", headers=stack.auth()).json()["items"] == []


def test_generating_with_no_token_is_401(stack):
    r = stack.client.post("/api/reports", json=report_body())
    assert r.status_code == 401


@pytest.mark.parametrize(
    "refs",
    [(REF3,), ("2026_05_999",), (REF1, REF1), ()],
    ids=["inactive security", "no such security", "duplicate", "none"],
)
def test_an_unknown_inactive_duplicate_or_empty_security_list_is_422_and_stores_nothing(
    stack, refs
):
    r = generate(stack, report_body(refs))
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert "2026_05_999" not in r.text
    assert stack.client.get("/api/reports", headers=stack.auth()).json()["items"] == []


def test_there_is_no_submit_route(stack):
    rid = generate(stack).json()["report_id"]
    r = stack.client.post(f"/api/reports/{rid}/submit", headers=stack.auth())
    assert r.status_code in (404, 405)


# ---- PATCH /api/reports/{id}/records/{record_id} ---------------------------------------


def _report_with_records(stack):
    rid = generate(stack).json()["report_id"]
    return rid, records_of(stack, rid)


def patch(stack, rid, record, body, version='"v1"', role=Role.OWNER):
    headers = stack.auth(role)
    if version is not None:
        headers["If-Match"] = version
    return stack.client.patch(
        f"/api/reports/{rid}/records/{record['id']}", json=body, headers=headers
    )


def report_version(rid) -> int:
    session = DatabaseSession.get_session()
    try:
        return session.query(ReportModel.row_version).filter(ReportModel.report_id == rid).scalar()
    finally:
        session.close()


def test_a_record_edit_recomputes_the_amounts_and_the_dates(stack):
    rid, (one, _two) = _report_with_records(stack)
    r = patch(stack, rid, one, {"extension_period": 6, "tds_flag": True})
    assert r.status_code == 200
    body = r.json()
    assert body["extension_period"] == 6 and body["tds_flag"] is True
    assert Decimal(body["interest_amount"]) == Decimal("60000.00")
    assert Decimal(body["tds_amount"]) == Decimal("6000.00")
    assert Decimal(body["chq_amount"]) == Decimal("54000.00")
    assert body["post_extension_due_date"] == "2027-02-01"
    assert body["row_version"] == 2
    assert r.headers["etag"] == '"v2"'


def test_a_record_edit_in_days_recomputes_the_due_date(stack):
    rid, (one, _two) = _report_with_records(stack)
    body = patch(stack, rid, one, {"extension_period_unit": "days", "extension_period": 10}).json()
    assert body["post_extension_due_date"] == "2026-08-11"
    assert Decimal(body["interest_amount"]) == Decimal("3333.33")  # x 10 days / 36000 (Q187)


def test_a_record_edit_changes_the_reports_update_date(stack):
    rid, (one, _two) = _report_with_records(stack)
    listed = lambda: stack.client.get("/api/reports", headers=stack.auth()).json()["items"][0]  # noqa: E731
    before_at = listed()["updated_at"]
    assert patch(stack, rid, one, {"interest_rate": "10"}).status_code == 200
    assert listed()["updated_at"] > before_at


def test_a_record_edit_raises_the_parent_reports_version_so_a_stale_approve_fails(stack):
    rid, (one, two) = _report_with_records(stack)
    before_version = report_version(rid)
    assert patch(stack, rid, one, {"interest_rate": "10"}).status_code == 200
    after_version = report_version(rid)
    assert after_version > before_version
    # the other record is untouched
    assert {x["id"]: x["row_version"] for x in records_of(stack, rid)} == {
        one["id"]: 2,
        two["id"]: 1,
    }
    # a second edit raises the parent again
    assert patch(stack, rid, one, {"interest_rate": "11"}, version='"v2"').status_code == 200
    assert report_version(rid) > after_version


def test_a_report_of_one_security_holds_only_that_security(stack):
    rid = generate(stack, report_body((REF2,))).json()["report_id"]
    assert [x["reference_id"] for x in records_of(stack, rid)] == [REF2]


def test_a_stale_if_match_is_409_edit_conflict_and_changes_nothing(stack):
    rid, (one, _two) = _report_with_records(stack)
    assert patch(stack, rid, one, {"interest_rate": "10"}).status_code == 200
    parent = report_version(rid)
    r = patch(stack, rid, one, {"interest_rate": "20"})  # still names v1
    assert r.status_code == 409 and r.json()["code"] == "edit_conflict"
    assert r.json()["current_version"] == 2
    assert NAME not in r.text
    assert Decimal(records_of(stack, rid)[0]["interest_rate"]) == Decimal("10")
    assert report_version(rid) == parent


@pytest.mark.parametrize("header", [None, "v1", 'W/"v1"', "*"])
def test_a_missing_or_malformed_if_match_is_428(stack, header):
    rid, (one, _two) = _report_with_records(stack)
    r = patch(stack, rid, one, {"interest_rate": "10"}, version=header)
    assert r.status_code == 428 and r.json()["code"] == "if_match_required"
    assert Decimal(records_of(stack, rid)[0]["interest_rate"]) == Decimal("12")


def test_a_viewer_cannot_edit_a_record(stack):
    rid, (one, _two) = _report_with_records(stack)
    r = patch(stack, rid, one, {"interest_rate": "10"}, role=Role.VIEWER)
    assert r.status_code == 403
    assert records_of(stack, rid)[0]["row_version"] == 1


def test_a_bookkeeper_may_edit_a_record(stack):
    rid, (one, _two) = _report_with_records(stack)
    assert patch(stack, rid, one, {"interest_rate": "10"}, role=Role.BOOKKEEPER).status_code == 200


def test_only_a_pending_reports_records_can_change(stack):
    rid, (one, _two) = _report_with_records(stack)
    DeclineReport(stack.container.get_uow, stack.container.event_bus).execute(rid)
    r = patch(stack, rid, one, {"interest_rate": "10"})
    assert r.status_code == 409 and r.json()["code"] == "conflict"
    assert Decimal(records_of(stack, rid)[0]["interest_rate"]) == Decimal("12")


def test_an_approved_report_is_not_editable_either(stack):
    rid, (one, _two) = _report_with_records(stack)
    session = DatabaseSession.get_session()
    session.query(ReportModel).filter(ReportModel.report_id == rid).update({"status": "Approved"})
    session.commit()
    session.close()
    assert patch(stack, rid, one, {"interest_rate": "10"}).status_code == 409


def test_a_record_of_another_report_or_a_missing_one_is_404_without_echo(stack):
    rid, (one, _two) = _report_with_records(stack)
    other = generate(stack).json()["report_id"]
    r = patch(stack, other, one, {"interest_rate": "10"})  # one belongs to rid
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    gone = stack.client.patch(
        f"/api/reports/{rid}/records/99999",
        json={"interest_rate": "10"},
        headers={**stack.auth(), "If-Match": '"v1"'},
    )
    assert gone.status_code == 404 and "99999" not in gone.text


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"extension_period": None},
        {"interest_rate": "101"},
        {"extension_period": -1},
        {"extension_period": 1000},
        {"amount": 5},
        {"tds_flag": "maybe"},
    ],
)
def test_a_bad_record_patch_is_422_and_changes_nothing(stack, body):
    rid, (one, _two) = _report_with_records(stack)
    r = patch(stack, rid, one, body)
    assert r.status_code == 422 and r.json()["code"] == "validation_failed"
    assert records_of(stack, rid)[0]["row_version"] == 1


def test_the_record_version_in_the_database_matches_the_etag(stack):
    rid, (one, _two) = _report_with_records(stack)
    r = patch(stack, rid, one, {"interest_rate": "10"})
    session = DatabaseSession.get_session()
    try:
        stored = session.query(ReportRecordModel.row_version).filter_by(id=one["id"]).scalar()
    finally:
        session.close()
    assert r.headers["etag"] == f'"v{stored}"'


# ---- R2 debt: every status, declined keeps its records -----------------------------------


def test_status_all_lists_every_status_newest_first_and_pages(stack):
    pending = generate(stack).json()["report_id"]
    declined = generate(stack).json()["report_id"]
    DeclineReport(stack.container.get_uow, stack.container.event_bus).execute(declined)
    body = stack.client.get("/api/reports", params={"status": "all"}, headers=stack.auth()).json()
    assert [(i["report_id"], i["status"]) for i in body["items"]] == [
        (declined, "rejected"),
        (pending, "pending"),
    ]
    page1 = stack.client.get(
        "/api/reports", params={"status": "all", "limit": 1}, headers=stack.auth()
    ).json()
    assert [i["report_id"] for i in page1["items"]] == [declined] and page1["next_cursor"]
    page2 = stack.client.get(
        "/api/reports",
        params={"status": "all", "limit": 1, "cursor": page1["next_cursor"]},
        headers=stack.auth(),
    ).json()
    assert [i["report_id"] for i in page2["items"]] == [pending]


def test_a_cursor_from_one_status_does_not_work_for_all(stack):
    for _ in range(2):
        generate(stack)
    cur = stack.client.get(
        "/api/reports", params={"status": "pending", "limit": 1}, headers=stack.auth()
    ).json()["next_cursor"]
    r = stack.client.get(
        "/api/reports", params={"status": "all", "cursor": cur}, headers=stack.auth()
    )
    assert r.status_code == 400


def test_the_default_list_is_still_pending_only(stack):
    generate(stack)
    declined = generate(stack).json()["report_id"]
    DeclineReport(stack.container.get_uow, stack.container.event_bus).execute(declined)
    items = stack.client.get("/api/reports", headers=stack.auth()).json()["items"]
    assert [i["status"] for i in items] == ["pending"]


def test_a_declined_report_keeps_its_records_for_reading(stack):
    rid = generate(stack).json()["report_id"]
    DeclineReport(stack.container.get_uow, stack.container.event_bus).execute(rid)
    rows = records_of(stack, rid)
    assert sorted(x["reference_id"] for x in rows) == [REF1, REF2]
    summary = stack.client.get(
        "/api/reports", params={"status": "rejected"}, headers=stack.auth()
    ).json()["items"][0]
    assert summary["record_count"] == 2
