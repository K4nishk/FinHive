"""Lane ASK-WEB (Q197a): a role confirms an Ask FinHive proposal exactly when it could make that
same change by hand on the normal route.

By hand a bookkeeper creates a security (`POST /api/securities`) and edits one (`PATCH /api/securities/{ref}`)
and both write at once; an extension only goes to the owner's queue. So a bookkeeper confirms a
drafted new security or edit and gets 403 on an extension; the owner confirms all; a viewer none.
Real app, real Container, real turn graph; only the model is faked.
"""

# ruff: noqa: F811 - `stack` is a fixture imported from test_api_agent_ask, then used as a parameter
from __future__ import annotations

import pytest
from fastapi import APIRouter, FastAPI
from loan_manager.api.confirm_policy import ConfirmPolicy, role_of_route
from loan_manager.api.deps import BookkeeperDep, OwnerDep
from loan_manager.application.interfaces.identity import Role
from loan_manager.domain.value_objects.status import CalculationMode
from loan_manager.infrastructure.database.models import SecurityModel

from .test_api_agent_ask import (  # noqa: F401 - `stack` is a fixture
    AMOUNT,
    DEPOSITOR,
    GROUP,
    NAME,
    REF,
    fake,
    rec,
    stack,
)
from .test_api_agent_confirm import (
    ORIGINAL_DUE,
    decide,
    draft,
    due_date,
    report_row,
)

NEW_BORROWER_STORED = "rohan kapadia"  # security names are stored lower-case
CREATE = f"Create a security for Rohan Kapadia in {GROUP} group, depositor {DEPOSITOR}, 150000"
CREATE_CALL = rec(
    calls=[("c1", "create_security", {"borrower_name": "N001", "borrower_group": "G001",
                                  "depositor_name": "D001", "amount": "AMOUNT_1"})]
)


def drafted_create(stack, role: Role) -> dict:
    stack.use(fake(CREATE_CALL, rec("I drafted that security. It waits for your confirmation.")))
    got = stack.ask(CREATE, role)
    assert got.status_code == 200
    return got.json()


def securities_named(name: str) -> int:
    from loan_manager.infrastructure.database.session import DatabaseSession

    with DatabaseSession.get_session() as session:
        # names are stored encrypted, so compare after loading, not in SQL
        return sum(
            1 for security in session.query(SecurityModel).all() if security.borrower_name == name
        )


def drafted_rename(stack, role: Role) -> dict:
    stack.use(
        fake(
            rec(calls=[("c1", "update_security", {"ref_id": REF, "borrower_name": "N001"})]),
            rec("I drafted that edit. It waits for your confirmation."),
        )
    )
    got = stack.ask(f"Rename the borrower on security {REF} to Rohan Kapadia", role)
    assert got.status_code == 200
    return got.json()


def borrower_of(ref: str = REF) -> str:
    from loan_manager.infrastructure.database.session import DatabaseSession

    with DatabaseSession.get_session() as session:
        return (
            session.query(SecurityModel)
            .filter(SecurityModel.reference_id == ref)
            .one()
            .borrower_name
        )


def version_of(body: dict) -> int:
    return body["proposal"]["row_version"]


# ---- a bookkeeper confirms what it may do by hand ----------------------------------------


@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.OWNER])
def test_a_new_security_proposal_can_be_confirmed_by_a_bookkeeper_and_by_the_owner(stack, role):
    body = drafted_create(stack, role)
    assert body["proposal"]["mode"] == "Create"
    assert body["can_confirm"] is True
    assert securities_named(NEW_BORROWER_STORED) == 0  # nothing yet

    got = decide(stack, "confirm", body["turn_id"], version_of(body), role)

    assert got.status_code == 200 and got.json()["status"] == "approved"
    assert securities_named(NEW_BORROWER_STORED) == 1  # the security exists now
    assert report_row(body["proposal"]["report_id"]) == ("Approved", stack.user_ids[role])


def test_an_edit_proposal_can_be_confirmed_by_a_bookkeeper(stack):
    body = drafted_rename(stack, Role.BOOKKEEPER)
    assert body["proposal"]["mode"] == "Update" and body["can_confirm"] is True
    assert borrower_of() != NEW_BORROWER_STORED

    got = decide(stack, "confirm", body["turn_id"], version_of(body), Role.BOOKKEEPER)

    assert got.status_code == 200 and got.json()["status"] == "approved"
    assert borrower_of() == NEW_BORROWER_STORED
    assert report_row(body["proposal"]["report_id"])[1] == stack.user_ids[Role.BOOKKEEPER]


def test_a_bookkeeper_can_cancel_a_proposal_it_could_have_confirmed(stack):
    body = drafted_create(stack, Role.BOOKKEEPER)

    got = decide(stack, "cancel", body["turn_id"], version_of(body), Role.BOOKKEEPER)

    assert got.status_code == 200 and got.json()["status"] == "rejected"
    assert securities_named(NEW_BORROWER_STORED) == 0
    decided = report_row(body["proposal"]["report_id"])
    assert decided == ("Declined", stack.user_ids[Role.BOOKKEEPER])


# ---- ...and not what is the owner's by hand ----------------------------------------------


def test_a_bookkeeper_gets_403_on_an_extension_and_the_owner_confirms_it(stack):
    """By hand a bookkeeper only proposes an extension; the owner approves it."""
    body = draft(stack, Role.BOOKKEEPER)
    assert body["proposal"]["mode"] == "Monthly" and body["can_confirm"] is False

    for action in ("confirm", "cancel"):
        got = decide(stack, action, body["turn_id"], version_of(body), Role.BOOKKEEPER)
        assert (got.status_code, got.json()["code"]) == (403, "forbidden")
    assert due_date() == ORIGINAL_DUE
    assert [s for _, s in stack.reports()] == ["Pending"]  # still in the owner's queue


# ---- the same checks as by hand: If-Match 409, conflicts, who decided -----------------


def test_a_bookkeepers_confirm_needs_the_version_it_saw(stack):
    body = drafted_create(stack, Role.BOOKKEEPER)

    stale = decide(stack, "confirm", body["turn_id"], version_of(body) + 5, Role.BOOKKEEPER)
    missing = decide(stack, "confirm", body["turn_id"], None, Role.BOOKKEEPER)

    assert (stale.status_code, stale.json()["code"]) == (409, "edit_conflict")
    assert missing.status_code == 428
    assert securities_named(NEW_BORROWER_STORED) == 0
    assert [s for _, s in stack.reports()] == ["Pending"]


def test_a_bookkeeper_cannot_confirm_a_turn_the_owner_asked(stack):
    body = drafted_create(stack, Role.OWNER)

    got = decide(stack, "confirm", body["turn_id"], version_of(body), Role.BOOKKEEPER)

    assert got.status_code == 404  # not their question: it looks like no turn at all
    assert securities_named(NEW_BORROWER_STORED) == 0


def test_a_confirmed_proposal_cannot_be_confirmed_twice(stack):
    body = drafted_create(stack, Role.BOOKKEEPER)
    first = decide(stack, "confirm", body["turn_id"], version_of(body), Role.BOOKKEEPER)
    again = decide(stack, "confirm", body["turn_id"], version_of(body), Role.BOOKKEEPER)

    assert first.status_code == 200
    assert (
        again.status_code == 409
    )  # a stale version, or no longer pending: never a second security
    assert securities_named(NEW_BORROWER_STORED) == 1


# ---- a viewer has no Confirm ---------------------------------------------------------


def test_a_viewer_is_answered_only_and_cannot_confirm_a_create_or_an_edit(stack):
    stack.use(fake(CREATE_CALL, rec("I cannot change securities for you.")))
    asked = stack.ask(CREATE, Role.VIEWER).json()
    assert asked["proposal"] is None and asked["can_confirm"] is False  # no change tool offered

    for draft_it in (drafted_create, drafted_rename):
        body = draft_it(stack, Role.OWNER)
        for action in ("confirm", "cancel"):
            got = decide(stack, action, body["turn_id"], version_of(body), Role.VIEWER)
            assert (got.status_code, got.json()["code"]) == (403, "forbidden")
        decide(stack, "cancel", body["turn_id"], version_of(body), Role.OWNER)  # tidy up
    assert securities_named(NEW_BORROWER_STORED) == 0
    assert borrower_of() != NEW_BORROWER_STORED


# ---- one source of truth: the policy reads the real routes --------------------------


def test_the_policy_gives_each_role_exactly_what_the_normal_route_gives_it(stack):
    """For every role: may it confirm a new security / an edit / an extension  <=>  could it make that
    change on the route a person uses by hand (the normal route's own 403)."""
    policy = ConfirmPolicy(stack.app)
    security = {"borrower_name": "x", "borrower_group": GROUP, "depositor_name": "y", "amount": 1}
    for role in Role:
        headers = stack.auth(role)
        creates = (
            stack.client.post("/api/securities", json=security, headers=headers).status_code != 403
        )
        patches = (
            stack.client.patch(
                f"/api/securities/{REF}",
                json={"amount": 2},
                headers={**headers, "If-Match": '"v1"'},
            ).status_code
            != 403
        )
        approves = (
            stack.client.post(
                "/api/approvals/RPT_x/approve", headers={**headers, "If-Match": '"v1"'}
            ).status_code
            != 403
        )
        assert policy.may_confirm(role, CalculationMode.CREATE) is creates, role
        assert policy.may_confirm(role, CalculationMode.UPDATE) is patches, role
        assert policy.may_confirm(role, CalculationMode.MONTHLY) is approves, role


@pytest.mark.parametrize(
    "mode", [CalculationMode.DELETE, CalculationMode.PAIDOFF, CalculationMode.DAILY]
)
def test_a_kind_that_waits_for_the_owner_by_hand_stays_owner_only(stack, mode):
    policy = ConfirmPolicy(stack.app)

    assert policy.role_for(mode) is Role.OWNER
    assert policy.may_confirm(Role.BOOKKEEPER, mode) is False


def test_the_policy_follows_a_route_whose_role_changes():
    """No second table: if the create route were owner-only, so would its confirm be."""
    def create(principal: OwnerDep) -> None: ...

    def patch(principal: BookkeeperDep) -> None: ...

    def approve(principal: OwnerDep) -> None: ...

    app = FastAPI()
    securities = APIRouter(prefix="/api/securities")
    securities.post("")(create)
    securities.patch("/{reference_id}")(patch)
    approvals = APIRouter(prefix="/api/approvals")
    approvals.post("/{report_id}/approve")(approve)
    app.include_router(securities)
    app.include_router(approvals)
    policy = ConfirmPolicy(app)

    assert policy.role_for(CalculationMode.CREATE) is Role.OWNER
    assert policy.role_for(CalculationMode.UPDATE) is Role.BOOKKEEPER
    assert policy.lowest_role() is Role.BOOKKEEPER


def test_a_route_with_no_role_rule_is_an_error_not_a_free_pass():
    with pytest.raises(RuntimeError):
        role_of_route(FastAPI(), "POST", "/api/securities")


# ---- an edit is refused if its security moved on after the proposal (Q197a, security version) ----


def amount_of(ref: str = REF) -> int:
    from loan_manager.infrastructure.database.session import DatabaseSession

    with DatabaseSession.get_session() as session:
        return session.query(SecurityModel).filter(SecurityModel.reference_id == ref).one().amount


def security_version(ref: str = REF) -> int:
    from loan_manager.infrastructure.database.session import DatabaseSession

    with DatabaseSession.get_session() as session:
        return (
            session.query(SecurityModel).filter(SecurityModel.reference_id == ref).one().row_version
        )


def hand_edit(stack, role: Role = Role.OWNER, amount: int = 4242) -> None:
    """The normal PATCH route, as a person editing the security by hand."""
    headers = {**stack.auth(role), "If-Match": f'"v{security_version()}"'}
    got = stack.client.patch(f"/api/securities/{REF}", json={"amount": amount}, headers=headers)
    assert got.status_code == 200, got.text


@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.OWNER])
def test_a_hand_edit_after_the_proposal_makes_the_confirm_409_and_the_hand_edit_survives(
    stack, role
):
    body = drafted_rename(stack, role)
    hand_edit(stack, amount=4242)
    moved_to = security_version()

    got = decide(stack, "confirm", body["turn_id"], version_of(body), role)

    assert got.status_code == 409
    problem = got.json()
    assert problem["code"] == "edit_conflict"
    assert problem["current_version"] == version_of(body)  # the report's (If-Match), C3 N8
    assert problem["security_version"] == moved_to  # the security's own
    assert amount_of() == 4242  # the hand edit survives
    assert borrower_of() != NEW_BORROWER_STORED  # the proposed edit did not apply
    assert report_row(body["proposal"]["report_id"]) == ("Pending", None)  # claim rolled back


def test_with_no_hand_edit_in_between_the_confirm_applies(stack):
    body = drafted_rename(stack, Role.BOOKKEEPER)

    got = decide(stack, "confirm", body["turn_id"], version_of(body), Role.BOOKKEEPER)

    assert got.status_code == 200 and got.json()["status"] == "approved"
    assert borrower_of() == NEW_BORROWER_STORED


def test_asking_again_after_a_conflict_gives_a_proposal_on_the_new_version(stack):
    first = drafted_rename(stack, Role.OWNER)
    hand_edit(stack)
    stale = decide(stack, "confirm", first["turn_id"], version_of(first), Role.OWNER)
    assert stale.status_code == 409
    # what the card's "Ask again" does first: cancel the stale proposal
    decide(stack, "cancel", first["turn_id"], version_of(first), Role.OWNER)

    second = drafted_rename(stack, Role.OWNER)
    got = decide(stack, "confirm", second["turn_id"], version_of(second), Role.OWNER)

    assert got.status_code == 200
    assert borrower_of() == NEW_BORROWER_STORED
    assert amount_of() == 4242  # the hand edit is still there


def test_an_edit_proposal_with_no_recorded_security_version_is_refused_not_applied(stack):
    from loan_manager.infrastructure.database.models import AgentTurnModel
    from loan_manager.infrastructure.database.session import DatabaseSession

    body = drafted_rename(stack, Role.OWNER)
    with DatabaseSession.get_session() as session:
        turn = session.get(AgentTurnModel, body["turn_id"])
        trace = dict(turn.react_trace)
        assert trace.pop("security_versions")  # it was recorded when the proposal was made
        turn.react_trace = trace
        session.commit()

    got = decide(stack, "confirm", body["turn_id"], version_of(body), Role.OWNER)

    assert (got.status_code, got.json()["code"]) == (409, "edit_conflict")
    assert borrower_of() != NEW_BORROWER_STORED


def test_the_approvals_route_is_unchanged_by_the_security_version_check(stack):
    """Desktop-visible behaviour stays: approving the same edit on the approvals route does not
    look at the security's version."""
    body = drafted_rename(stack, Role.OWNER)
    hand_edit(stack)

    got = stack.client.post(
        f"/api/approvals/{body['proposal']['report_id']}/approve",
        headers={**stack.auth(Role.OWNER), "If-Match": f'"v{version_of(body)}"'},
    )

    assert got.status_code == 200
    assert borrower_of() == NEW_BORROWER_STORED


def test_a_new_security_or_an_extension_has_no_security_version_to_check(stack):
    created = drafted_create(stack, Role.BOOKKEEPER)
    got = decide(stack, "confirm", created["turn_id"], version_of(created), Role.BOOKKEEPER)
    assert got.status_code == 200  # a create names no existing security

    extended = draft(stack, Role.OWNER)
    hand_edit(stack)  # a hand edit does not stop an extension: its approval never read the version
    got = decide(stack, "confirm", extended["turn_id"], version_of(extended), Role.OWNER)
    assert got.status_code == 200


# ---- C3 S1: a hand edit DURING the turn counts too (the version is read before the turn) -------


class EditsTheSecurityOnCall:
    """A model port that, on its `call_number`-th call, makes a hand edit of the security with the
    PATCH route's own use case (`UpdateSecurity(strict=True)`), then answers from the script. So the
    edit lands in the middle of the turn, after the proposal tool has already read the security."""

    def __init__(self, stack, inner, call_number: int, amount: int = 4242) -> None:
        self._stack, self._inner, self._at, self._amount = stack, inner, call_number, amount
        self.calls = 0

    def complete(self, messages, tools=None):
        self.calls += 1
        if self.calls == self._at:
            from loan_manager.application.dtos.security_dto import SecurityUpdateDTO
            from loan_manager.application.use_cases.securities.update_security import UpdateSecurity

            UpdateSecurity(self._stack.container.get_uow, self._stack.container.clock).execute(
                REF, SecurityUpdateDTO(amount=self._amount), security_version(), strict=True
            )
        return self._inner.complete(messages, tools)


def rename_script():
    return fake(
        rec(calls=[("c1", "update_security", {"ref_id": REF, "borrower_name": "N001"})]),
        rec("I drafted that edit. It waits for your confirmation."),
    )


@pytest.mark.parametrize("role", [Role.BOOKKEEPER, Role.OWNER])
def test_a_hand_edit_in_the_middle_of_the_turn_makes_the_confirm_409_and_the_hand_edit_survives(
    stack, role
):
    """C3 S1: the proposal tool read the security at step 1; a hand edit landed while the model wrote
    its reply (step 2); the version used to be read only AFTER the turn, so it was taken as the
    base and the confirm overwrote the hand edit."""
    stack.use(EditsTheSecurityOnCall(stack, rename_script(), call_number=2, amount=4242))
    asked = stack.ask(f"Rename the borrower on security {REF} to Rohan Kapadia", role)
    assert asked.status_code == 200
    body = asked.json()
    assert body["proposal"]["mode"] == "Update"
    assert amount_of() == 4242  # the hand edit is in, before any confirm

    got = decide(stack, "confirm", body["turn_id"], version_of(body), role)

    assert got.status_code == 409
    assert got.json()["code"] == "edit_conflict"
    assert amount_of() == 4242  # not put back to the proposal's snapshot
    assert borrower_of() != NEW_BORROWER_STORED
    assert report_row(body["proposal"]["report_id"]) == ("Pending", None)


def test_the_conflict_body_says_which_version_is_the_securities_and_which_is_the_reports(stack):
    """C3 N8: `current_version` is the one `If-Match` names (the REPORT's); the security's own version
    has its own member, so a client that retries with `current_version` never sends a security's."""
    stack.use(EditsTheSecurityOnCall(stack, rename_script(), call_number=2))
    body = stack.ask(f"Rename the borrower on security {REF} to Rohan Kapadia").json()
    moved_to = security_version()

    got = decide(stack, "confirm", body["turn_id"], version_of(body))

    problem = got.json()
    assert got.status_code == 409 and problem["code"] == "edit_conflict"
    assert problem["current_version"] == version_of(body)  # the report's, unchanged
    assert problem["security_version"] == moved_to  # the security's
    assert NAME not in got.text and str(AMOUNT) not in got.text
