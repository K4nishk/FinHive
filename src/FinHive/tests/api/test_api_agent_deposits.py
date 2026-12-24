"""Q220: Ask FinHive proposes a new deposit and an edit of one. Real app, real turn graph, made-up
data; only the model is faked. A person confirms, and the other list is never touched.
"""

# ruff: noqa: F811 - `stack` is a fixture imported from test_api_agent_ask, then used as a parameter
from __future__ import annotations

import json
from datetime import date, datetime

import pytest
from finhive_app.api.confirm_policy import role_of_route
from finhive_app.application.interfaces.identity import Role
from finhive_app.domain.entities.security import Security
from finhive_app.domain.value_objects.money import Money
from finhive_app.domain.value_objects.reference_id import ReferenceId
from finhive_app.domain.value_objects.status import SecurityStatus

from .test_api_agent_ask import AMOUNT, REF, fake, rec, stack  # noqa: F401 - a fixture
from .test_api_agent_confirm import decide

DEP = "D2026_05_1"
DEP_GROUP = "grpcobalt"  # made up, and in the Deposits list only
DEP_NAME = "quillondrake"
NEW_NAME = "rohan kapadia"


@pytest.fixture
def s(stack):
    with stack.container.get_uow() as uow:
        uow.deposits.add(
            Security(
                id=None, reference_id=ReferenceId(DEP), borrower_name=DEP_NAME,
                borrower_group=DEP_GROUP, depositor_name="wendelmarsh", depositor_group=None,
                amount=Money(222222), giving_date=date(2026, 1, 1), due_period=None,
                due_date=date(2026, 9, 1), status=SecurityStatus.ACTIVE, is_active=True,
                created_at=datetime(2026, 1, 1), updated_at=datetime(2026, 1, 1),
            )
        )
        uow.commit()
    return stack


def rows(stack, name: str) -> dict:
    with stack.container.get_uow() as uow:
        found = uow.deposits if name == "deposits" else uow.securities
        return {str(r.reference_id): r for r in found.get_all_active()}


# A name that only a deposit holds is not confirmed (Q001) until the model has looked it up.
FIND_GROUP = (rec(calls=[("c0", "resolve_entity", {"text": "Q001"})]),)


def ask(stack, text: str, tool: str, args: dict, role: Role = Role.BOOKKEEPER) -> dict:
    stack.use(
        fake(*FIND_GROUP, rec(calls=[("c1", tool, args)]), rec("I drafted that. It waits for you."))
        if tool == "create_security"
        else fake(rec(calls=[("c1", tool, args)]), rec("I drafted that. It waits for you."))
    )
    got = stack.ask(text, role)
    assert got.status_code == 200, got.text
    return got.json()


NEW = {"borrower_name": "N001", "borrower_group": "G001", "depositor_name": "D001",
       "amount": "AMOUNT_1"}


def new_entry(stack, word: str, **over) -> dict:
    text = f"Create a {word} for Rohan Kapadia in {DEP_GROUP} group, depositor wendelmarsh, 150000"
    return ask(stack, text, "create_security", {**NEW, **over})


def confirm(stack, body: dict, role: Role = Role.BOOKKEEPER):
    return decide(stack, "confirm", body["turn_id"], body["proposal"]["row_version"], role)


def test_a_new_deposit_is_proposed_confirmed_and_can_be_undone(s):
    securities = set(rows(s, "securities"))
    body = new_entry(s, "deposit", list="deposit_list")
    assert (body["proposal"]["mode"], body["proposal"]["list_name"]) == ("Create", "deposits")
    assert body["can_confirm"] is True
    assert set(rows(s, "deposits")) == {DEP}  # nothing yet

    got = confirm(s, body)

    assert got.status_code == 200, got.text
    (made,) = set(rows(s, "deposits")) - {DEP}
    assert made == "D2026_06_1"
    assert rows(s, "deposits")[made].borrower_name == NEW_NAME
    assert set(rows(s, "securities")) == securities

    report_id = body["proposal"]["report_id"]
    report = s.client.get(f"/api/approvals/{report_id}", headers=s.auth()).json()
    undone = s.client.post(
        f"/api/approvals/{report_id}/revert",
        headers={**s.auth(), "If-Match": f'"v{report["row_version"]}"'},
    )
    assert undone.status_code == 200, undone.text
    assert set(rows(s, "deposits")) == {DEP}
    assert set(rows(s, "securities")) == securities


def test_the_list_comes_from_the_users_own_word_when_the_model_names_none(s):
    assert new_entry(s, "deposit")["proposal"]["list_name"] == "deposits"


def test_an_unclear_list_is_asked_about_and_nothing_is_drafted(s):
    llm = fake(*FIND_GROUP, rec(calls=[("c1", "create_security", NEW)]), rec("A security or a deposit?"))
    s.use(llm)
    text = f"Add Rohan Kapadia in {DEP_GROUP} group, depositor wendelmarsh, 150000"
    body = s.ask(text, Role.BOOKKEEPER).json()
    assert body["proposal"] is None and s.reports() == []
    assert "CONFIRM_REQUIRED" in json.dumps(llm.requests[-1], default=str)


def test_an_edit_of_a_deposit_changes_that_deposit_only(s):
    body = ask(s, f"Rename the borrower on {DEP} to Rohan Kapadia", "update_security",
               {"ref_id": DEP, "borrower_name": "N001"})
    assert (body["proposal"]["mode"], body["proposal"]["list_name"]) == ("Update", "deposits")

    got = confirm(s, body)

    assert got.status_code == 200, got.text
    assert rows(s, "deposits")[DEP].borrower_name == NEW_NAME
    assert int(rows(s, "deposits")[DEP].amount) == 222222
    assert rows(s, "securities")[REF].borrower_name != NEW_NAME
    assert int(rows(s, "securities")[REF].amount) == AMOUNT


def test_a_hand_edit_of_the_deposit_after_the_proposal_refuses_the_confirm(s):
    body = ask(s, f"Rename the borrower on {DEP} to Rohan Kapadia", "update_security",
               {"ref_id": DEP, "borrower_name": "N001"})
    version = rows(s, "deposits")[DEP].row_version
    edited = s.client.patch(
        f"/api/deposits/{DEP}", json={"amount": 4242},
        headers={**s.auth(), "If-Match": f'"v{version}"'},
    )
    assert edited.status_code == 200, edited.text

    got = confirm(s, body)

    assert (got.status_code, got.json()["code"]) == (409, "edit_conflict")
    assert int(rows(s, "deposits")[DEP].amount) == 4242
    assert rows(s, "deposits")[DEP].borrower_name == DEP_NAME


def test_a_deposit_that_waits_is_not_proposed_twice(s):
    call = {"ref_id": DEP, "borrower_name": "N001"}
    text = f"Rename the borrower on {DEP} to Rohan Kapadia"
    assert ask(s, text, "update_security", call)["proposal"] is not None
    assert ask(s, text, "update_security", call)["proposal"] is None


def test_the_same_role_may_write_either_list_by_hand(s):
    """The confirm policy reads the securities routes for both lists: they must agree."""
    for method, path in (("POST", ""), ("PATCH", "/{reference_id}")):
        assert role_of_route(s.app, method, f"/api/deposits{path}") is role_of_route(
            s.app, method, f"/api/securities{path}"
        )
