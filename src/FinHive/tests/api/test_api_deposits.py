"""Wave 5, lane DEPOSITS (Q209): the Deposits routes, and the proof that the two lists never mix,
through the real Container on a throwaway ledger. Made-up data only; the clock is fixed.
"""

from __future__ import annotations

import csv
import io
import json
import secrets
import time
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.application.agent.tool_registry import parse_args
from finhive_app.application.agent.tools.read_tools import build_read_registry
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.application.use_cases.securities.get_matches import GetMatches
from finhive_app.application.use_cases.securities.recompute_statuses import RecomputeAllStatuses
from finhive_app.container import Container
from finhive_app.domain.entities.security import Security
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.reference_id import ReferenceId
from finhive_app.domain.value_objects.status import SecurityStatus
from finhive_app.infrastructure.database.session import DatabaseSession

TODAY = date(2026, 5, 15)
EMAILS = {
    Role.OWNER: "owner@finhive.local",
    Role.BOOKKEEPER: "bookkeeper@finhive.local",
    Role.VIEWER: "viewer@finhive.local",
}
# Made-up names and an amount that exist in ONE list only, so a leak into the other shows.
ONLY_DEPOSIT = "quorvexdepositor"
ONLY_SECURITY = "plimsollsecurity"

NEW = {
    "borrower_name": "Ravi Kumar",
    "borrower_group": "Sharma",
    "depositor_name": "Meera Iyer",
    "amount": 100000,
    "giving_date": "2026-05-01",
    "due_date": "2026-09-15",
}


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.clock = FixedClock(TODAY)
    provider = container.identity_provider()
    headers = {}
    for role, email in EMAILS.items():
        password = secrets.token_urlsafe(16)
        uid = provider.add_account(email, password)
        container.memberships().add(Membership(uid, "org-1", "Test Org", role, True))
        headers[role] = {
            "Authorization": f"Bearer {provider.sign_in(email, password).access_token}"
        }

    class Stack:
        pass

    s = Stack()
    s.container = container
    s.client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s.auth = lambda role=Role.OWNER: headers[role]
    yield s
    container.shutdown()


def v(version: int) -> dict:
    return {"If-Match": f'"v{version}"'}


def add(stack, list_name: str, **changes) -> dict:
    answer = stack.client.post(
        f"/api/{list_name}", json={**NEW, **changes}, headers=stack.auth()
    )
    assert answer.status_code == 201, answer.text
    return answer.json()


def rows(stack, list_name: str) -> list[dict]:
    return stack.client.get(f"/api/{list_name}?limit=500", headers=stack.auth()).json()["items"]


# ---- the routes ------------------------------------------------------------------------------


def test_create_reads_back_with_a_deposit_reference_id_and_lower_cased_names(stack):
    made = stack.client.post("/api/deposits", json=NEW, headers=stack.auth(Role.BOOKKEEPER))
    assert made.status_code == 201
    body = made.json()
    assert body["reference_id"] == "D2026_05_1"
    assert made.headers["Location"] == "/api/deposits/D2026_05_1"
    assert made.headers["ETag"] == '"v1"'
    assert body["borrower_name"] == "ravi kumar" and body["status"] == "Active"
    assert [r["reference_id"] for r in rows(stack, "deposits")] == ["D2026_05_1"]
    read = stack.client.get("/api/deposits/D2026_05_1", headers=stack.auth(Role.VIEWER))
    assert read.status_code == 200 and read.json()["paidoff_pending"] is False


def test_deposit_ids_sort_by_year_month_and_number_not_as_text(stack):
    for _ in range(11):
        add(stack, "deposits")
    refs = [r["reference_id"] for r in rows(stack, "deposits")]
    assert refs[:3] == ["D2026_05_1", "D2026_05_2", "D2026_05_3"] and refs[-1] == "D2026_05_11"


def test_deposit_ids_of_two_years_sort_by_the_year_first(stack):
    add(stack, "deposits")
    with stack.container.get_uow() as uow:
        for ref in ("D2027_01_1", "D2025_12_1"):
            row = uow.deposits.get_by_reference_id("D2026_05_1")
            row.id, row.reference_id = None, ReferenceId(ref)
            uow.deposits.add(row)
        uow.commit()
    want = ["D2025_12_1", "D2026_05_1", "D2027_01_1"]
    assert [r["reference_id"] for r in rows(stack, "deposits")] == want


def test_facets_hold_the_deposit_values_only(stack):
    add(stack, "deposits", depositor_name=ONLY_DEPOSIT)
    add(stack, "securities", depositor_name=ONLY_SECURITY)
    for list_name, mine, other in (
        ("deposits", ONLY_DEPOSIT, ONLY_SECURITY),
        ("securities", ONLY_SECURITY, ONLY_DEPOSIT),
    ):
        got = stack.client.get(
            f"/api/{list_name}/facets?field=depositor_name", headers=stack.auth()
        ).json()
        assert got["values"] == [mine] and other not in got["values"]


def test_edit_needs_if_match_and_a_stale_version_changes_nothing(stack):
    ref = add(stack, "deposits")["reference_id"]
    url = f"/api/deposits/{ref}"
    assert stack.client.patch(url, json={"amount": 5}, headers=stack.auth()).status_code == 428
    ok = stack.client.patch(url, json={"amount": 5}, headers={**stack.auth(), **v(1)})
    assert ok.status_code == 200 and ok.json()["amount"] == 5 and ok.headers["ETag"] == '"v2"'
    stale = stack.client.patch(url, json={"amount": 6}, headers={**stack.auth(), **v(1)})
    assert stale.status_code == 409 and stale.json()["current_version"] == 2
    assert rows(stack, "deposits")[0]["amount"] == 5


def test_the_same_bounds_as_securities(stack):
    for change in (
        {"amount": -1},
        {"amount": 10**12 + 1},
        {"borrower_name": "x" * 201},
        {"giving_date": "1899-12-31"},
        {"reference_id": "D2026_05_9"},
    ):
        got = stack.client.post("/api/deposits", json={**NEW, **change}, headers=stack.auth())
        assert got.status_code == 422, change
    assert rows(stack, "deposits") == []


def test_delete_needs_the_version_and_the_id_is_not_issued_again(stack):
    ref = add(stack, "deposits")["reference_id"]
    url = f"/api/deposits/{ref}"
    assert stack.client.delete(url, headers=stack.auth()).status_code == 428
    assert stack.client.delete(url, headers={**stack.auth(), **v(9)}).status_code == 409
    assert stack.client.delete(url, headers={**stack.auth(), **v(1)}).status_code == 204
    assert rows(stack, "deposits") == []
    assert add(stack, "deposits")["reference_id"] == "D2026_05_2"


def test_deleting_holds_the_id_even_where_the_counter_never_saw_it(stack):
    add(stack, "deposits")
    with stack.container.get_uow() as uow:
        row = uow.deposits.get_by_reference_id("D2026_05_1")
        row.id, row.reference_id = None, ReferenceId("D2026_05_7")
        uow.deposits.add(row)  # straight in: the month's counter still says 1
        uow.commit()
    gone = stack.client.delete("/api/deposits/D2026_05_7", headers={**stack.auth(), **v(1)})
    assert gone.status_code == 204
    assert add(stack, "deposits")["reference_id"] == "D2026_05_8"


def test_a_viewer_reads_and_cannot_write_and_no_token_is_401(stack):
    ref = add(stack, "deposits")["reference_id"]
    viewer = {**stack.auth(Role.VIEWER), **v(1)}
    writes = [
        ("POST", "/api/deposits", NEW),
        ("PATCH", f"/api/deposits/{ref}", {"amount": 1}),
        ("DELETE", f"/api/deposits/{ref}", None),
        (
            "POST",
            "/api/deposits/extend",
            {"reference_ids": [ref], "extension_period": 1, "interest_rate": "1"},
        ),
    ]
    for method, url, body in writes:
        assert stack.client.request(method, url, json=body, headers=viewer).status_code == 403, url
        assert stack.client.request(method, url, json=body).status_code == 401, url
    for url in ("", "/facets?field=status", "/matches", "/export", f"/{ref}"):
        assert stack.client.get(f"/api/deposits{url}", headers=viewer).status_code == 200, url
        assert stack.client.get(f"/api/deposits{url}").status_code == 401, url
    assert rows(stack, "deposits")[0]["row_version"] == 1


# ---- the two lists never mix -------------------------------------------------------------------


@pytest.fixture
def both(stack):
    """One overdue-next-month row in each list, each with a name of its own."""
    security = add(stack, "securities", borrower_name=ONLY_SECURITY, amount=111111)
    deposit = add(stack, "deposits", borrower_name=ONLY_DEPOSIT, amount=222222)
    return stack, security["reference_id"], deposit["reference_id"]


def test_neither_list_shows_the_others_rows(both):
    stack, security, deposit = both
    assert [r["reference_id"] for r in rows(stack, "securities")] == [security]
    assert [r["reference_id"] for r in rows(stack, "deposits")] == [deposit]
    found = stack.client.post(
        "/api/securities/search", json={"borrower_name": ONLY_DEPOSIT}, headers=stack.auth()
    ).json()
    assert found["total"] == 0


def test_an_id_of_one_list_is_unknown_to_the_other_lists_routes(both):
    stack, security, deposit = both
    for url, ref in (("/api/securities", deposit), ("/api/deposits", security)):
        assert stack.client.get(f"{url}/{ref}", headers=stack.auth()).status_code == 404
        headers = {**stack.auth(), **v(1)}
        patched = stack.client.patch(f"{url}/{ref}", json={"amount": 1}, headers=headers)
        assert patched.status_code == 404
        assert stack.client.delete(f"{url}/{ref}", headers=headers).status_code in (404, 409)
    assert [r["amount"] for r in rows(stack, "securities")] == [111111]
    assert [r["amount"] for r in rows(stack, "deposits")] == [222222]


def test_no_report_lookup_portfolio_or_export_of_the_securities_holds_a_deposit(both):
    stack, security, deposit = both
    owner = stack.auth()
    said = []
    for url in (
        "/api/lookups/borrower_name",
        "/api/portfolio/summary",
        "/api/securities/export?format=csv",
    ):
        got = stack.client.get(url, headers=owner)
        assert got.status_code == 200, (url, got.text)
        said.append(got.text)
    calculated = stack.client.post(
        "/api/calculations",
        json={
            "mode": "Monthly",
            "filters": {},
            "interest_rate": "2",
            "commission_rate": "0",
            "extension_period": 3,
            "extension_period_unit": "months",
        },
        headers=owner,
    )
    assert calculated.status_code == 200, calculated.text
    said.append(calculated.text)
    everything = "\n".join(said)
    assert ONLY_SECURITY in everything  # the control: the security is there
    assert ONLY_DEPOSIT not in everything and deposit not in everything
    assert "222222" not in everything and "333333" not in everything
    # a report cannot be made of a deposit either
    made = stack.client.post(
        "/api/reports",
        json={
            "mode": "Monthly",
            "interest_rate": "2",
            "commission_rate": "0",
            "extension_period": 3,
            "extension_period_unit": "months",
            "records": [{"reference_id": deposit}],
        },
        headers=owner,
    )
    assert made.status_code in (404, 422), made.text


def test_ask_finhive_reads_both_lists_apart_and_sends_no_name(both):
    """Q220 and Q225: Ask reads deposits too, each list on its own and never added together, and
    a name from either list is a code before anything goes to the model."""
    stack, security, deposit = both
    registry = build_read_registry(stack.container.get_uow, stack.container.clock)

    def ask(tool: str, **args) -> dict:
        return registry.handler(tool)(parse_args(tool, args))

    found = ask("query_securities", status="active")
    summary = ask("get_portfolio_summary")
    for name, ref, amount in (
        ("security_list", security, "111111"),
        ("deposit_list", deposit, "222222"),
    ):
        assert found[name]["ref_ids"] == [ref]
        assert Decimal(found[name]["total_amount"]) == Decimal(amount)
        assert Decimal(summary[name]["total_exposure"]) == Decimal(amount)
        # a named list is read alone
        assert ask("query_securities", status="active", list=name)["ref_ids"] == [ref]

    names = ask("resolve_entity", text=ONLY_DEPOSIT)
    assert ONLY_DEPOSIT in [c["value"] for c in names["deposit_list"]["candidates"]]
    assert ONLY_DEPOSIT not in [c["value"] for c in names["security_list"]["candidates"]]

    # the real ids of both lists are valid arguments, and each uses its own math
    interest = {
        ref: ask("calculate_interest", ref_id=ref, rate=10, months=1)
        for ref in (security, deposit)
    }
    assert Decimal(interest[security]["interest"]) == Decimal("925.93")
    assert Decimal(interest[deposit]["deposit_list"]["interest"]) == Decimal("1852")  # 1851.85

    said = [found, summary, names, *interest.values()]
    assert "333333" not in repr(said).replace(",", "")  # the two lists added together

    token_map = stack.container.get_start_agent_conversation().execute().token_map
    prompt = token_map.tokenise_prompt(f"total for {ONLY_DEPOSIT} and {ONLY_SECURITY}")
    sent = [prompt, *(token_map.tokenise_observation(result) for result in said)]
    for secret in (ONLY_DEPOSIT, ONLY_SECURITY, "111111", "222222"):
        assert secret not in repr(sent).replace(",", "").lower()
    assert deposit in repr(sent) and security in repr(sent)  # the control: ids do go


def test_the_deposits_export_holds_the_deposits_only_and_guards_formulas(both):
    stack, security, deposit = both
    add(stack, "deposits", borrower_name="=HYPERLINK(1)", depositor_name="+cmd", amount=1)
    got = stack.client.get("/api/deposits/export?format=csv", headers=stack.auth(Role.VIEWER))
    assert got.status_code == 200
    assert 'filename="deposits_export_' in got.headers["Content-Disposition"]
    table = list(csv.DictReader(io.StringIO(got.text)))
    assert sorted(r["reference_id"] for r in table) == ["D2026_05_1", "D2026_05_2"]
    assert ONLY_SECURITY not in got.text and security not in got.text
    hostile = next(r for r in table if r["amount"] == "1")
    assert hostile["borrower_name"] == "'=hyperlink(1)" and hostile["depositor_name"] == "'+cmd"
    xlsx = stack.client.get("/api/deposits/export?format=xlsx", headers=stack.auth())
    from openpyxl import load_workbook

    sheet = load_workbook(io.BytesIO(xlsx.content)).active
    assert sheet.title == "Deposits"
    assert all(c.data_type != "f" for row in sheet.iter_rows() for c in row)


def test_the_status_recompute_covers_both_lists_and_counts_the_securities(stack):
    with stack.container.get_uow() as uow:
        for repo, ref in ((uow.securities, "2026_01_001"), (uow.deposits, "D2026_01_1")):
            repo.add(
                Security(
                    id=None,
                    reference_id=ReferenceId(ref),
                    borrower_name="a",
                    borrower_group="b",
                    depositor_name="c",
                    depositor_group=None,
                    amount=Money(1),
                    giving_date=date(2026, 1, 1),
                    due_period=None,
                    due_date=date(2026, 2, 1),
                    status=SecurityStatus.ACTIVE,  # stale: it is past due today
                    is_active=True,
                    created_at=date(2026, 1, 1),
                    updated_at=date(2026, 1, 1),
                )
            )
        uow.commit()
    assert RecomputeAllStatuses(stack.container.get_uow, stack.container.clock).execute() == 1
    assert rows(stack, "securities")[0]["status"] == "Overdue"
    assert rows(stack, "deposits")[0]["status"] == "Overdue"


# ---- the mark (item 4) -------------------------------------------------------------------------


def matches(stack) -> dict:
    return stack.client.get("/api/deposits/matches", headers=stack.auth(Role.VIEWER)).json()


@pytest.mark.parametrize(
    "change",
    [
        {"borrower_name": "ravi kumarr"},
        {"depositor_name": "meera iyerr"},
        {"amount": 100001},
        {"giving_date": "2026-05-02"},
        {"due_date": "2026-09-16"},
    ],
)
def test_a_twin_needs_all_five_values_equal(stack, change):
    add(stack, "securities")
    add(stack, "deposits", **change)
    assert matches(stack) == {"securities": [], "deposits": []}


def test_a_row_with_the_same_five_values_is_marked_on_both_sides(stack):
    security = add(stack, "securities")["reference_id"]
    other = add(stack, "securities", amount=5)["reference_id"]
    # groups and letter case are not part of the match
    twin = add(stack, "deposits", borrower_name="RAVI kumar", borrower_group="another")
    add(stack, "deposits", amount=6)
    got = matches(stack)
    assert got == {"securities": [security], "deposits": [twin["reference_id"]]}
    assert other not in got["securities"]
    assert "ravi" not in json.dumps(got)


def test_a_twin_links_nothing_an_edit_of_one_side_leaves_the_other(stack):
    security = add(stack, "securities")["reference_id"]
    deposit = add(stack, "deposits")["reference_id"]
    before = rows(stack, "securities")
    edited = stack.client.patch(
        f"/api/deposits/{deposit}", json={"amount": 7}, headers={**stack.auth(), **v(1)}
    )
    assert edited.status_code == 200
    assert rows(stack, "securities") == before
    assert matches(stack) == {"securities": [], "deposits": []}
    stack.client.patch(
        f"/api/securities/{security}", json={"amount": 8}, headers={**stack.auth(), **v(1)}
    )
    assert rows(stack, "deposits")[0]["amount"] == 7


def test_the_matches_of_1000_and_1000_rows(stack, capsys):
    """Q209's scale: about 20 of 1,000 match. The time is printed (run with -s)."""

    def record(prefix: str, i: int, amount: int) -> Security:
        return Security(
            id=None,
            reference_id=ReferenceId(f"{prefix}2026_05_{i}"),
            borrower_name=f"borrower {i % 300}",
            borrower_group="g",
            depositor_name=f"depositor {i % 40}",
            depositor_group=None,
            amount=Money(amount),
            giving_date=date(2026, 1, 1 + i % 28),
            due_period=None,
            due_date=date(2026, 9, 1),
            status=SecurityStatus.ACTIVE,
            is_active=True,
            created_at=date(2026, 1, 1),
            updated_at=date(2026, 1, 1),
        )

    with stack.container.get_uow() as uow:
        for i in range(1000):
            uow.securities.add(record("", i, 1000 + i))
            uow.deposits.add(record("D", i, 1000 + i if i < 20 else 9_000_000 + i))
        uow.commit()
    started = time.perf_counter()
    securities, deposits = GetMatches(stack.container.get_uow).execute()
    took = time.perf_counter() - started
    with capsys.disabled():
        print(f"\nmatches of 1,000 + 1,000 rows: {took * 1000:.0f} ms")
    assert len(securities) == len(deposits) == 20
    assert took < 5
    started = time.perf_counter()
    assert len(rows(stack, "deposits")) == 500
    with capsys.disabled():
        print(f"one page of 500 deposits: {(time.perf_counter() - started) * 1000:.0f} ms")
