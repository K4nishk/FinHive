"""People and PANs (Q215 to Q217, Q221), through the real Container. Made-up names and PANs only."""

from __future__ import annotations

import io
import logging
import secrets
from datetime import date

import pytest
from fastapi.testclient import TestClient
from finhive_app import config
from finhive_app.api.app import create_app, service_routers
from finhive_app.application.interfaces.clock import FixedClock
from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.container import Container
from finhive_app.infrastructure.database.models import PersonPanModel
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.infrastructure.security import key_provider
from sqlalchemy import text

A, B, C = "ABCPD1234E", "QWEPR5678T", "ZXCPV4321M"
MASK = {A: "xxxxxxxx4E", B: "xxxxxxxx8T", C: "xxxxxxxx1M"}


@pytest.fixture
def stack():
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.clock = FixedClock(date(2026, 5, 15))
    provider = container.identity_provider()
    headers = {}
    for role in Role:
        email, password = f"{role.value}@finhive.local", secrets.token_urlsafe(16)
        uid = provider.add_account(email, password)
        container.memberships().add(Membership(uid, "org-1", "Test Org", role, True))
        token = provider.sign_in(email, password).access_token
        headers[role] = {"Authorization": f"Bearer {token}"}

    class Stack:
        pass

    s = Stack()
    s.client = TestClient(
        create_app(container, extra_routers=service_routers()), raise_server_exceptions=False
    )
    s.auth = lambda role=Role.OWNER: headers[role]
    s.container = container
    add(s, "securities", "Ravi Mehta", "Anil Kumar")
    add(s, "deposits", "ravi  mehta", "Pooja Iyer")
    yield s
    container.shutdown()


def add(stack, list_name, borrower, depositor, amount=1000):
    made = stack.client.post(
        f"/api/{list_name}",
        json={
            "borrower_name": borrower, "borrower_group": "grp", "depositor_name": depositor,
            "amount": amount, "giving_date": "2026-05-01", "due_date": "2026-09-01",
        },
        headers=stack.auth(),
    )
    assert made.status_code == 201, made.text
    return made.json()


def people(stack, role=Role.OWNER) -> dict:
    answer = stack.client.get("/api/people", headers=stack.auth(role))
    assert answer.status_code == 200, answer.text
    return {p["name"].lower(): p for p in answer.json()["items"]}


def save(stack, name, pan, version=None, role=Role.OWNER, **more):
    return stack.client.put(
        "/api/people/pan",
        json={"name": name, "pan": pan, "row_version": version, **more},
        headers=stack.auth(role),
    )


def reveal(stack, person_id, role=Role.OWNER):
    return stack.client.post(f"/api/people/{person_id}/pan/reveal", headers=stack.auth(role))


def upload(stack, *rows, header="Party,PAN", role=Role.OWNER, data=None, name="made-up.csv"):
    body = data if data is not None else "\n".join([header, *rows]).encode()
    return stack.client.post(
        "/api/people/pan-imports", files={"file": (name, body)}, headers=stack.auth(role)
    )


def commit(stack, import_id, *lines):
    return stack.client.post(
        f"/api/people/pan-imports/{import_id}/commit",
        json={"accepted_lines": list(lines)},
        headers=stack.auth(),
    )


def actions(stack) -> list[tuple]:
    answer = stack.client.get("/api/people/pan-events", headers=stack.auth())
    return [(e["action"], (e["name"] or "").lower()) for e in answer.json()["items"]]


def test_one_person_in_both_lists_is_one_row(stack):
    found = people(stack)
    assert sorted(found) == ["anil kumar", "pooja iyer", "ravi mehta"]
    ravi = found["ravi mehta"]
    assert (ravi["roles"], ravi["lists"]) == (["borrower"], ["securities", "deposits"])
    assert ravi["pan_masked"] is None and ravi["person_id"] is None


def test_the_owner_adds_reveals_changes_and_removes_and_each_is_recorded(stack):
    first = save(stack, "RAVI MEHTA", A.lower())
    assert first.status_code == 200, first.text
    pid = first.json()["person_id"]
    assert A not in first.text
    for role in Role:  # everybody sees the mask and nobody the PAN
        assert people(stack, role)["ravi mehta"]["pan_masked"] == MASK[A]
    shown = reveal(stack, pid)
    assert shown.json() == {"pan": A} and shown.headers["cache-control"] == "no-store"
    assert save(stack, "ravi mehta", B, version=1).json()["row_version"] == 2
    assert reveal(stack, pid).json() == {"pan": B}
    url = f"/api/people/{pid}/pan"
    stale = stack.client.delete(url, headers={**stack.auth(), "If-Match": '"v1"'})
    assert stale.status_code == 409
    gone = stack.client.delete(url, headers={**stack.auth(), "If-Match": '"v2"'})
    assert gone.status_code == 204
    assert people(stack)["ravi mehta"]["person_id"] is None
    assert reveal(stack, pid).status_code == 404
    assert [a for a, _ in actions(stack)] == ["removed", "revealed", "changed", "revealed", "added"]
    assert {n for _, n in actions(stack)} == {"ravi mehta"}  # the record still says whose (Q227)
    assert save(stack, "ravi mehta", A).json()["person_id"] != pid  # nor to somebody else's


@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.VIEWER])
def test_only_the_owner_changes_removes_and_imports(stack, role):
    pid = save(stack, "ravi mehta", A).json()["person_id"]
    before = actions(stack)
    refused = [
        save(stack, "ravi mehta", B, version=1, role=role),
        save(stack, "anil kumar", B, role=role, allow_shared=True),
        stack.client.delete(
            f"/api/people/{pid}/pan", headers={**stack.auth(role), "If-Match": '"v1"'}
        ),
        stack.client.get("/api/people/pan-events", headers=stack.auth(role)),
        upload(stack, f"Anil Kumar,{B}", role=role),
    ]
    assert [r.status_code for r in refused] == [403] * 5
    assert actions(stack) == before


def test_a_bookkeeper_may_show_a_pan_a_viewer_may_not_and_the_record_says_which_role(stack):
    pid = save(stack, "ravi mehta", A).json()["person_id"]
    refused = reveal(stack, pid, Role.VIEWER)
    assert refused.status_code == 403 and A not in refused.text
    assert reveal(stack, pid, Role.BOOKKEEPER).json() == {"pan": A}
    items = stack.client.get("/api/people/pan-events", headers=stack.auth()).json()["items"]
    assert [(e["action"], e["by_role"]) for e in items] == [
        ("revealed", "bookkeeper"),
        ("added", "owner"),
    ]


def add_person(stack, name, pan, role=Role.BOOKKEEPER, **more):
    return stack.client.post(
        "/api/people", json={"name": name, "pan": pan, **more}, headers=stack.auth(role)
    )


def test_a_bookkeeper_adds_a_person_or_a_first_pan_and_each_is_recorded(stack):
    made = add_person(stack, "  Deepak   Rao ", A)
    assert made.status_code == 200 and made.json()["close_name"] is None, made.text
    found = people(stack)["deepak rao"]
    assert (found["lists"], found["pan_masked"]) == ([], MASK[A])
    assert save(stack, "ravi mehta", B, role=Role.BOOKKEEPER).status_code == 200
    assert actions(stack) == [("added", "ravi mehta"), ("added", "deepak rao")]
    with stack.container.get_uow() as uow:
        who = uow._session.execute(text("SELECT user_id FROM pan_events")).scalars().all()
    assert len(set(who)) == 1 and who[0]
    again = save(stack, "ravi mehta", C, role=Role.BOOKKEEPER)
    assert (again.status_code, again.json()["code"]) == (409, "edit_conflict")


def test_an_added_person_is_refused_when_there_warned_when_close_and_never_shares_a_pan(stack):
    there = add_person(stack, "RAVI mehta", A)
    assert (there.status_code, there.json()["code"]) == (409, "person_exists")
    close = add_person(stack, "Pooja Iyr", A)
    assert close.json()["person_id"] is None
    assert close.json()["close_name"].lower() == "pooja iyer"
    assert "pooja iyr" not in people(stack)
    assert add_person(stack, "Pooja Iyr", A, accept_close=True).json()["person_id"]
    shared = add_person(stack, "Deepak Rao", A)
    assert (shared.status_code, shared.json()["code"]) == (409, "pan_used_by_other")
    assert add_person(stack, "Deepak Rao", A, allow_shared=True).status_code == 403
    assert save(stack, "ravi mehta", A, role=Role.BOOKKEEPER).json()["code"] == "pan_used_by_other"
    assert add_person(stack, "Deepak Rao", A, Role.OWNER, allow_shared=True).status_code == 200
    assert add_person(stack, "Someone Else", B, Role.VIEWER).status_code == 403
    assert add_person(stack, "   ", B).status_code == 422
    assert add_person(stack, "Someone Else", "nope").status_code == 422


def test_a_save_is_refused_for_a_stranger_a_bad_pan_a_stale_view_and_a_shared_pan(stack):
    assert save(stack, "nobody here", A).status_code == 404
    bad = save(stack, "ravi mehta", "ABCD12345E")
    assert bad.status_code == 422 and "ABCD12345E" not in bad.text
    assert save(stack, "ravi mehta", A).status_code == 200
    assert save(stack, "ravi mehta", B).json()["code"] == "edit_conflict"  # they saw no PAN
    shared = save(stack, "anil kumar", A)
    assert (shared.status_code, shared.json()["code"]) == (409, "pan_used_by_other")
    assert save(stack, "anil kumar", A, allow_shared=True).status_code == 200
    assert save(stack, "x" * 201, A).status_code == 422


def test_the_record_holds_the_name_encrypted_and_never_the_pan(stack):
    save(stack, "ravi mehta", A)
    with stack.container.get_uow() as uow:
        row = uow._session.execute(text("SELECT * FROM pan_events")).one()._mapping
    assert row["key_version"] == 1 and b"Ravi" not in row["name_ct"]
    assert all(A not in str(value) for value in row.values())


def test_an_old_record_without_a_name_shows_the_holder_of_the_pan_still(stack):
    pid = save(stack, "ravi mehta", A).json()["person_id"]
    with stack.container.get_uow() as uow:
        uow._session.execute(text("UPDATE pan_events SET name_ct = NULL, key_version = NULL"))
        uow.commit()
    assert actions(stack) == [("added", "ravi mehta")]
    url = f"/api/people/{pid}/pan"
    stack.client.delete(url, headers={**stack.auth(), "If-Match": '"v1"'})
    assert actions(stack) == [("removed", "ravi mehta"), ("added", "")]


def test_a_reveal_that_cannot_be_recorded_shows_nothing(stack, monkeypatch):
    pid = save(stack, "ravi mehta", A).json()["person_id"]
    from finhive_app.infrastructure.repositories import sqlalchemy_person_pan_repo as repo

    def broken(self, event):
        raise RuntimeError("the record could not be written")

    monkeypatch.setattr(repo.SqlAlchemyPersonPanRepository, "record", broken)
    answer = reveal(stack, pid)
    assert answer.status_code == 500 and A not in answer.text


def test_the_import_sorts_every_row_and_writes_nothing_until_the_commit(stack):
    add(stack, "deposits", "Deepak Rao", "Kavita Verma")
    save(stack, "Kavita Verma", C)
    made = upload(
        stack,
        f"ravi MEHTA,{A}",  # 2 ready
        f"Pooja Iyr,{B}",  # 3 near
        "Anil Kumar,ABC123",  # 4 wrong format
        f"Kavita Verma,{C}",  # 5 saved already
        "Someone Else,LKJPH1111G",  # 6 in neither list
        f",{A}",  # 7 no name
        "Deepak Rao,MNBPV2222C",  # 8 and 9: two PANs for one name
        "Deepak Rao,MNBPV3333C",
        f"Ravi Mehta,{A}",  # 10 the same as line 2
    )
    assert made.status_code == 201, made.text
    p = made.json()
    assert [(r["line"], r["person"], r["pan_masked"]) for r in p["ready"]] == [
        (2, "ravi mehta", MASK[A])
    ]
    assert [(r["line"], r["reasons"], r["can_accept"]) for r in p["held"]] == [
        (3, ["near_name"], True),
        (4, ["wrong_format"], False),
        (8, ["two_pans_for_one_name"], True),
        (9, ["two_pans_for_one_name"], True),
    ]
    assert (p["not_found"], p["already_saved"], p["no_name"]) == (["Someone Else"], 1, 1)
    for pan in (A, B, C, "LKJPH1111G", "MNBPV2222C", "ABC123"):
        assert pan not in made.text
    assert people(stack)["ravi mehta"]["pan_masked"] is None  # nothing written yet

    for lines, code in (((4,), "row_cannot_be_accepted"), ((99,), "row_cannot_be_accepted"),
                        ((8, 9), "one_pan_per_person")):
        refused = commit(stack, p["import_id"], *lines)
        assert refused.status_code == 422 and refused.json()["errors"][0]["code"] == code
    done = commit(stack, p["import_id"], 3, 9)
    assert done.json() == {"added": 3, "changed": 0, "left_out": 2}
    found = people(stack)
    assert found["ravi mehta"]["pan_masked"] == MASK[A]
    assert found["pooja iyer"]["pan_masked"] == MASK[B]  # the name in FinHive, not the file's
    assert reveal(stack, found["deepak rao"]["person_id"]).json() == {"pan": "MNBPV3333C"}
    assert found["anil kumar"]["pan_masked"] is None and "someone else" not in found
    assert commit(stack, p["import_id"]).status_code == 404  # once only


def test_the_import_holds_a_different_or_a_borrowed_pan(stack):
    save(stack, "Ravi Mehta", A)
    p = upload(stack, f"Ravi Mehta,{B}", f"Anil Kumar,{A}").json()
    assert p["ready"] == []
    assert [(r["reasons"], r["saved_masked"]) for r in p["held"]] == [
        (["differs_from_saved"], MASK[A]),
        (["pan_used_by_other"], None),
    ]
    assert commit(stack, p["import_id"], 2).json() == {"added": 0, "changed": 1, "left_out": 1}
    assert people(stack)["ravi mehta"]["pan_masked"] == MASK[B]


def test_a_change_after_the_preview_stops_the_commit(stack):
    p = upload(stack, f"Ravi Mehta,{A}").json()
    save(stack, "Ravi Mehta", B)
    late = commit(stack, p["import_id"])
    assert (late.status_code, late.json()["code"]) == (409, "ledger_changed")
    assert people(stack)["ravi mehta"]["pan_masked"] == MASK[B]


def test_a_pan_sheet_cannot_be_committed_as_a_list_or_by_somebody_else(stack):
    import_id = upload(stack, f"Ravi Mehta,{A}").json()["import_id"]
    as_list = stack.client.post(f"/api/imports/{import_id}/commit", headers=stack.auth())
    assert as_list.status_code == 404
    discard = stack.client.delete(f"/api/people/pan-imports/{import_id}", headers=stack.auth())
    assert discard.status_code == 204
    assert commit(stack, import_id).status_code == 404


@pytest.mark.parametrize(
    "header, code",
    [("Party,Amount", "header_missing_required"), ("Party,PAN,PAN No", "header_duplicate")],
)
def test_a_file_without_its_two_columns_is_refused(stack, header, code):
    answer = upload(stack, f"Ravi Mehta,{A},x", header=header)
    assert answer.status_code == 422 and answer.json()["errors"][0]["code"] == code
    assert A not in answer.text


def test_an_excel_file_with_other_columns_is_read(stack):
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["No.", "Customer Name", "PAN No."])
    book.active.append([1, "Ravi Mehta", A])
    out = io.BytesIO()
    book.save(out)
    made = upload(stack, data=out.getvalue(), name="made-up.xlsx")
    assert [r["pan_masked"] for r in made.json()["ready"]] == [MASK[A]]


def test_a_pan_is_in_no_export_no_log_and_not_readable_in_the_ledger(stack, caplog):
    caplog.set_level(logging.DEBUG)
    pid = save(stack, "Ravi Mehta", A).json()["person_id"]
    reveal(stack, pid)
    commit(stack, upload(stack, f"Anil Kumar,{B}", "Pooja Iyer,BAD").json()["import_id"])
    save(stack, "Pooja Iyer", "NOTAPAN123")
    for url in ("/api/securities/export", "/api/deposits/export", "/api/securities", "/api/people"):
        answer = stack.client.get(url, headers=stack.auth())
        assert answer.status_code == 200 and A.encode() not in answer.content, url
    for secret in (A, B, "NOTAPAN123"):
        assert secret not in caplog.text
    session = DatabaseSession.get_session()
    try:
        cells = session.execute(text("SELECT name_ct, pan_ct FROM person_pans")).all()
        assert len(cells) == 2
        for cell in (bytes(c) for row in cells for c in row):
            assert A.encode() not in cell and b"mehta" not in cell.lower()
        versions = {v for (v,) in session.query(PersonPanModel.key_version)}
        assert versions == {key_provider.active_key_version()}
    finally:
        session.close()
