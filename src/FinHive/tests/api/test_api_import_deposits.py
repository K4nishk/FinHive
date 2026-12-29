"""Wave 5, lane DEPOSITS (Q209): `Import Deposits` beside `Import Securities`. Each fills its own
list only, a commit goes only where its preview went, and a deposit is never replaced by import.
Real Container on a throwaway ledger; made-up data only.
"""

from __future__ import annotations

import secrets
from datetime import date

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.container import Container
from finhive_app.infrastructure.database.session import DatabaseSession

TODAY = date(2026, 5, 15)
HEADER = "reference_id,borrower_name,borrower_group,depositor_name,amount,giving_date,due_date\n"


def sheet(*rows: str) -> bytes:
    return (HEADER + "".join(r + "\n" for r in rows)).encode()


def row(reference: str = "", name: str = "made up", amount: int = 100) -> str:
    return f"{reference},{name},grp,dep,{amount},2026-05-01,2026-09-01"


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.clock = FixedClock(TODAY)
    provider = container.identity_provider()
    headers = {}
    for role in (Role.OWNER, Role.VIEWER):
        email, password = f"{role.value}@finhive.local", secrets.token_urlsafe(16)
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


def upload(stack, data: bytes, target: str | None = None, role=Role.OWNER):
    query = f"?target={target}" if target else ""
    return stack.client.post(
        f"/api/imports{query}",
        files={"file": ("made-up.csv", data, "text/csv")},
        headers=stack.auth(role),
    )


def commit(stack, import_id: str, target: str | None = None):
    query = f"?target={target}" if target else ""
    return stack.client.post(f"/api/imports/{import_id}/commit{query}", headers=stack.auth())


def refs(stack, list_name: str) -> list[str]:
    answer = stack.client.get(f"/api/{list_name}?limit=500", headers=stack.auth())
    return [r["reference_id"] for r in answer.json()["items"]]


def codes(preview: dict) -> list[str]:
    return [p["code"] for p in preview["problems"]]


@pytest.mark.parametrize(
    "target, mine, other, first_id",
    [
        ("deposits", "deposits", "securities", "D2026_05_1"),
        ("securities", "securities", "deposits", "2026_05_001"),
        (None, "securities", "deposits", "2026_05_001"),  # as before this lane
    ],
)
def test_each_import_fills_its_own_list_only(stack, target, mine, other, first_id):
    previewed = upload(stack, sheet(row()), target)
    assert previewed.status_code == 201, previewed.text
    assert previewed.json()["target"] == (target or "securities")
    assert refs(stack, mine) == [] and refs(stack, other) == []
    done = commit(stack, previewed.json()["import_id"], target)
    assert done.status_code == 200 and done.json()["inserted"] == 1
    assert refs(stack, mine) == [first_id]
    assert refs(stack, other) == []


@pytest.mark.parametrize(
    "previewed_for, sent", [("deposits", "securities"), ("securities", "deposits")]
)
def test_a_commit_aimed_at_the_other_list_writes_nothing_and_keeps_the_preview(
    stack, previewed_for, sent
):
    import_id = upload(stack, sheet(row()), previewed_for).json()["import_id"]
    refused = commit(stack, import_id, sent)
    assert refused.status_code == 409 and refused.json()["code"] == "import_target_mismatch"
    assert refs(stack, "securities") == [] and refs(stack, "deposits") == []
    assert commit(stack, import_id, previewed_for).status_code == 200
    assert len(refs(stack, "securities")) + len(refs(stack, "deposits")) == 1


def test_a_commit_that_names_no_target_goes_where_the_preview_went(stack):
    import_id = upload(stack, sheet(row()), "deposits").json()["import_id"]
    assert commit(stack, import_id).status_code == 200
    assert refs(stack, "securities") == [] and refs(stack, "deposits") == ["D2026_05_1"]


@pytest.mark.parametrize(
    "target, wrong_id", [("deposits", "2026_05_007"), ("securities", "D2026_05_7")]
)
def test_a_row_with_an_id_of_the_other_list_is_refused(stack, target, wrong_id):
    """The swapped file: the securities sheet given to Import Deposits, or the reverse."""
    previewed = upload(stack, sheet(row(wrong_id), row()), target).json()
    preview = previewed["preview"]
    assert preview["total_new"] == 1 and preview["total_invalid"] == 1
    assert codes(preview) == ["reference_id_other_list"]
    done = commit(stack, previewed["import_id"], target).json()
    assert done["inserted"] == 1 and done["skipped"] == 1
    mine = "deposits" if target == "deposits" else "securities"
    assert len(refs(stack, mine)) == 1 and wrong_id not in refs(stack, mine)


def test_a_deposit_that_exists_is_replaced_only_after_approval(stack):
    first = upload(stack, sheet(row()), "deposits").json()["import_id"]
    commit(stack, first, "deposits")
    before = stack.client.get("/api/deposits", headers=stack.auth()).json()["items"]
    previewed = upload(stack, sheet(row("D2026_05_1", "someone else", 999)), "deposits").json()
    assert previewed["preview"]["total_replace"] == 1
    done = commit(stack, previewed["import_id"], "deposits").json()
    assert done["inserted"] == 0 and done["queued"] == 1
    assert stack.client.get("/api/deposits", headers=stack.auth()).json()["items"] == before
    url = f"/api/approvals/{done['report_id']}"
    report = stack.client.get(url, headers=stack.auth()).json()
    assert report["list_name"] == "deposits"
    approved = stack.client.post(
        f"{url}/approve",
        json={},
        headers={**stack.auth(), "If-Match": f'"v{report["row_version"]}"'},
    )
    assert approved.status_code == 200, approved.text
    after = stack.client.get("/api/deposits", headers=stack.auth()).json()["items"]
    assert [(d["borrower_name"], d["amount"]) for d in after] == [("someone else", 999)]
    assert stack.client.get("/api/securities", headers=stack.auth()).json()["items"] == []


def test_a_deleted_deposit_id_is_not_issued_again_by_import(stack):
    first = upload(stack, sheet(row()), "deposits").json()["import_id"]
    commit(stack, first, "deposits")
    gone = stack.client.delete(
        "/api/deposits/D2026_05_1", headers={**stack.auth(), "If-Match": '"v1"'}
    )
    assert gone.status_code == 204
    preview = upload(stack, sheet(row("D2026_05_1")), "deposits").json()["preview"]
    assert codes(preview) == ["reference_id_retired"]


def test_an_explicit_deposit_id_is_kept_and_moves_the_deposit_counter_only(stack):
    import_id = upload(stack, sheet(row("D2026_05_40"), row()), "deposits").json()["import_id"]
    assert commit(stack, import_id, "deposits").json()["inserted"] == 2
    assert refs(stack, "deposits") == ["D2026_05_40", "D2026_05_41"]
    security = upload(stack, sheet(row())).json()["import_id"]
    commit(stack, security)
    assert refs(stack, "securities") == ["2026_05_001"]


def test_the_bounds_apply_to_deposits(stack):
    preview = upload(stack, sheet(row(amount=10**12 + 1), row("D9999_05_1")), "deposits").json()
    assert codes(preview["preview"]) == ["value_out_of_range", "value_out_of_range"]


def test_a_viewer_cannot_import_deposits_and_an_unknown_target_is_refused(stack):
    assert upload(stack, sheet(row()), "deposits", role=Role.VIEWER).status_code == 403
    assert upload(stack, sheet(row()), "loans").status_code == 422
    assert refs(stack, "deposits") == []


@pytest.mark.parametrize(
    ("target", "reference"), [("securities", "2026_05_001"), ("deposits", "D2026_05_1")]
)
def test_an_approved_import_replacement_cannot_be_reverted(stack, target, reference):
    """By design: REPLACE is never undone. The refusal changes nothing."""
    commit(stack, upload(stack, sheet(row()), target).json()["import_id"], target)
    previewed = upload(stack, sheet(row(reference, "someone else", 999)), target).json()
    report_id = commit(stack, previewed["import_id"], target).json()["report_id"]
    url = f"/api/approvals/{report_id}"

    def act(action):
        version = stack.client.get(url, headers=stack.auth()).json()["row_version"]
        headers = {**stack.auth(), "If-Match": f'"v{version}"'}
        return stack.client.post(f"{url}/{action}", json={}, headers=headers)

    def state():
        ledger = stack.client.get(f"/api/{target}", headers=stack.auth()).json()["items"]
        return ledger, stack.client.get(url, headers=stack.auth()).json()

    assert act("approve").status_code == 200
    before = state()
    refused = act("revert")
    assert refused.status_code == 409
    assert refused.json()["code"] == "unrecognized_report_mode"
    assert state() == before and before[1]["status"] == "approved"
    assert [d["borrower_name"] for d in before[0]] == ["someone else"]
