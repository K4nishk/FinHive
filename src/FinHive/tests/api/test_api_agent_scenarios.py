"""Ask FinHive end to end, as a person would use it on the demo ledger: real HTTP API, real turn
graph, masking, role check, tools and ledger. Only the model is scripted.

The script answers with the tokens its tool results hold, so the figures in an answer are the ones
the person would read; each is checked against the ledger's own routes.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from finhive_app.application.interfaces.identity import Role
from finhive_app.infrastructure.security.key_provider import set_active_key_ring

from tests.api.ask_scenario_support import TODAY, URL, Script, build, question, reply, results


@pytest.fixture
def stack(monkeypatch):
    s = build(monkeypatch)
    yield s
    s.container.shutdown()


@pytest.fixture
def empty(monkeypatch):
    s = build(monkeypatch, seeded=False)
    yield s
    s.container.shutdown()


def inr(amount: int | Decimal) -> str:
    from finhive_app.application.agent.tools.read_format import format_inr

    return format_inr(Decimal(amount))


def total(rows: list[dict], status: str, **where: str) -> tuple[int, int]:
    """(count, rupees) of the ledger rows with this status."""
    found = [
        r for r in rows
        if r["status"] == status and all(r[k] == v for k, v in where.items())
    ]
    return len(found), sum(int(r["amount"]) for r in found)


def names_of(stack) -> set[str]:
    rows = stack.rows("/api/securities") + stack.rows("/api/deposits")
    fields = ("borrower_name", "borrower_group", "depositor_name", "depositor_group")
    return {r[f] for r in rows for f in fields if r[f]}


def assert_masked(stack, port: Script, *typed: str) -> None:
    """No stored name (of five letters or more: the demo's "b1" is inside other words) and no
    stored amount of a thousand or more was ever sent to the model, nor any text in `typed`."""
    sent = port.sent().lower()
    for name in names_of(stack):
        if len(name) >= 5:
            assert name.lower() not in sent, "a stored name was sent"
    for text in typed:
        assert text.lower() not in sent, "typed text was sent"
    for row in stack.rows("/api/securities") + stack.rows("/api/deposits"):
        for shape in (str(int(row["amount"])), f"{int(row['amount']):,}"):
            assert f'"{shape}' not in sent and f" {shape}" not in sent, "an amount was sent"


# ---- dues and totals, checked against the ledger ----------------------------------------------


def two_list_totals(messages: list[dict]) -> dict:
    found = results(messages)[-1]
    s, d = found["security_list"], found["deposit_list"]
    return reply(
        f"Securities: {s['count']} totalling {s['total_amount']}. "
        f"Deposits: {d['count']} totalling {d['total_amount']}."
    )


@pytest.mark.parametrize("status", ["overdue", "active"])
def test_the_dues_of_both_lists_are_the_ledgers_and_are_not_added_together(stack, status):
    port = stack.use(Script(reply(None, ("query_securities", {"status": status})), two_list_totals))

    got = stack.ask(f"What is {status} now?").json()

    s_count, s_sum = total(stack.rows("/api/securities"), status.title())
    d_count, d_sum = total(stack.rows("/api/deposits"), status.title())
    assert got["outcome"] == "answered"
    assert got["answer"] == (
        f"Securities: {s_count} totalling {inr(s_sum)}. Deposits: {d_count} totalling {inr(d_sum)}."
    )
    assert_masked(stack, port)


def test_one_group_is_counted_from_its_own_rows(stack):
    def answer(messages):
        found = results(messages)[-1]
        return reply(f"{found['count']} overdue, {found['total_amount']}.")

    port = stack.use(
        Script(
            lambda m: reply(None, (
                "query_securities",
                {"status": "overdue", "list": "security_list",
                 "borrower_group": question(m).split()[2]},
            )),
            answer,
        )
    )

    got = stack.ask("What does SHARMA GROUP owe that is overdue?").json()

    count, rupees = total(
        stack.rows("/api/securities"), "Overdue", borrower_group="sharma group"
    )
    assert got["answer"] == f"{count} overdue, {inr(rupees)}."
    assert_masked(stack, port, "sharma")


@pytest.mark.parametrize("typed", ["rakesh sharma", "Rakesh SHARMA"])
def test_one_person_typed_in_any_case_is_found_and_stays_masked(stack, typed):
    def query(messages):
        token = next(w.strip("?") for w in question(messages).split() if w.startswith("B0"))
        return reply(None, (
            "query_securities",
            {"status": "overdue", "list": "security_list", "borrower_name": token},
        ))

    port = stack.use(
        Script(query, lambda m: reply(f"Overdue: {results(m)[-1]['total_amount']}."))
    )

    got = stack.ask(f"How much is overdue from {typed}?").json()

    _, rupees = total(
        stack.rows("/api/securities"), "Overdue", borrower_name="rakesh sharma"
    )
    assert got["answer"] == f"Overdue: {inr(rupees)}."
    assert_masked(stack, port, "rakesh", "sharma")


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("rakesh shrma", ["rakesh sharma"]),  # misspelt
        ("sharma", ["anil sharma", "rakesh sharma", "sunita sharma", "vikram sharma"]),
    ],
)
def test_a_name_that_is_not_exact_is_asked_about_and_never_sent(stack, typed, expected):
    """A misspelt name, and a family name four people share: the model is told to ask, and gets
    tokens for the candidates, which the person reads as names."""

    def resolve(messages):
        token = next(w.strip("?") for w in question(messages).split() if w.startswith("Q0"))
        return reply(None, ("resolve_entity", {"text": token, "list": "security_list"}))

    def ask_back(messages):
        found = results(messages)[-1]
        assert found["confirm_required"] is True
        people = [c["value"] for c in found["candidates"] if c["field"] == "borrower_name"]
        return reply("Did you mean " + " or ".join(people) + "?")

    port = stack.use(Script(resolve, ask_back))

    got = stack.ask(f"What does {typed} owe?").json()

    assert got["answer"] == "Did you mean " + " or ".join(expected) + "?"
    assert_masked(stack, port, "shrma", "sharma")


def test_the_largest_borrowers_of_each_list_are_the_ledgers(stack):
    def answer(messages):
        found = results(messages)[-1]
        return reply(" ".join(
            f"{found[key]['top'][0]['borrower_name']} {found[key]['top'][0]['exposure']} of "
            f"{found[key]['total_exposure']}."
            for key in ("security_list", "deposit_list")
        ))

    port = stack.use(Script(reply(None, ("get_portfolio_summary", {"limit": 1})), answer))

    got = stack.ask("Who owes the most?").json()

    expected = []
    for path in ("/api/securities", "/api/deposits"):
        owed: dict[str, int] = {}
        for row in stack.rows(path):
            if row["status"] in ("Active", "Overdue"):
                owed[row["borrower_name"]] = owed.get(row["borrower_name"], 0) + int(row["amount"])
        top = max(owed, key=owed.get)
        expected.append(f"{top} {inr(owed[top])} of {inr(sum(owed.values()))}.")
    assert got["answer"] == " ".join(expected)
    assert_masked(stack, port)


def test_a_follow_up_question_carries_nothing_over_on_the_web(stack):
    """Each question is a fresh turn: the model sees this question only. The panel says so."""
    port = stack.use(Script(reply("Did you mean one of them?"), reply("I need the name.")))
    stack.ask("What does sharma owe?")

    stack.ask("yes, the first one")

    second = port.requests[1]["messages"]
    assert [m["role"] for m in second] == ["system", "user"]


# ---- a model that goes wrong ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        ("The total is AMOUNT_99.", "incomplete_answer"),  # a token it was never given
        ("B099 owes the most.", "incomplete_answer"),
        ("There are 99 overdue securities.", "incomplete_answer"),  # a count it was never given
        ("Security 2026_01_099 is overdue.", "incomplete_answer"),
        ("The total is Rs 5,00,000.", "blocked_plaintext"),  # a sum of its own
        ("It is about 20 lakh.", "blocked_plaintext"),
        ("rakesh sharma owes the most.", "blocked_plaintext"),  # a stored name it never saw
    ],
)
def test_an_invented_figure_or_name_is_not_shown(stack, answer, outcome):
    stack.use(Script(reply(None, ("query_securities", {"status": "overdue"})), reply(answer)))

    got = stack.ask("What is overdue?")

    assert got.status_code == 200
    assert got.json()["outcome"] == outcome
    assert answer not in got.text


@pytest.mark.parametrize(
    "call",
    [
        ("mark_paidoff", {"ref_id": "2026_04_001"}),  # no such tool: Ask cannot pay off
        ("delete_security", {"ref_id": "2026_04_001"}),
        ("query_securities", "{status: overdue"),  # broken JSON
        ("query_securities", ["overdue"]),
        ("extend_security", {"ref_id": "2026_04_001", "months": 3, "rate": 0.12}),
    ],
)
def test_an_unknown_tool_or_bad_arguments_change_nothing(stack, call):
    before = stack.rows("/api/securities")
    port = stack.use(Script(reply(None, call), reply("I could not do that.")))

    got = stack.ask("Please extend security 2026_04_001 and mark it paid off.")

    assert got.status_code == 200
    assert got.json()["proposal"] is None
    assert results(port.requests[-1]["messages"])[-1]["error"]["code"] == "INVALID_ARGS"
    assert stack.rows("/api/securities") == before


# ---- changes: drafted, confirmed, and checked in the ledger ------------------------------------


def confirm(stack, body: dict, role: Role = Role.OWNER):
    version = body["proposal"]["row_version"]
    return stack.client.post(
        f"{URL}/{body['turn_id']}/confirm",
        headers={**stack.auth(role), "If-Match": f'"v{version}"'},
    )


def row(stack, ref: str, path: str = "/api/securities") -> dict:
    return next(r for r in stack.rows(path) if r["reference_id"] == ref)


def drafted(messages: list[dict]) -> dict:
    return reply("The change is proposed and awaits your approval.")


def test_an_extension_has_the_ledgers_interest_and_moves_only_when_confirmed(stack):
    ref = "2026_04_001"
    before = row(stack, ref)
    stack.use(Script(
        reply(None, ("extend_security", {"ref_id": ref, "months": 3, "rate": 12})), drafted
    ))

    body = stack.ask(f"Extend security {ref} by 3 months at 12%").json()

    record = body["proposal"]["records"][0]
    assert Decimal(record["interest_amount"]) == Decimal(before["amount"]) * 12 * 3 / 1200
    assert row(stack, ref) == before  # only proposed
    assert confirm(stack, body).status_code == 200
    after = row(stack, ref)
    assert after["giving_date"] == before["due_date"]
    assert after["due_date"] == "2026-10-10"
    assert after["amount"] == before["amount"]


def test_an_undated_security_is_extended_to_the_date_the_person_gave(stack):
    ref = next(r["reference_id"] for r in stack.rows("/api/securities") if r["due_date"] is None)
    stack.use(Script(
        reply(None, ("extend_security",
                     {"ref_id": ref, "months": 3, "rate": 12, "new_due_date": "2027-03-15"})),
        drafted,
    ))

    body = stack.ask(f"Extend security {ref} by 3 months at 12% to 15 March 2027").json()

    assert confirm(stack, body).status_code == 200
    assert row(stack, ref)["due_date"] == "2027-03-15"


def test_a_group_batch_extends_only_its_overdue_rows(stack):
    def batch(messages):
        token = next(w for w in question(messages).split() if w.startswith("G0"))
        return reply(None, (
            "extend_overdue_batch", {"borrower_group": token, "months": 3, "rate": 12}
        ))

    mine = [
        r for r in stack.rows("/api/securities")
        if r["borrower_group"] == "sharma group" and r["status"] == "Overdue"
    ]
    port = stack.use(Script(batch, drafted))

    body = stack.ask("Extend all overdue securities of sharma group by 3 months at 12%").json()

    records = body["proposal"]["records"]
    assert sorted(r["reference_id"] for r in records) == sorted(r["reference_id"] for r in mine)
    assert sum(Decimal(r["interest_amount"]) for r in records) == (
        sum(Decimal(r["amount"]) for r in mine) * 12 * 3 / 1200
    )
    assert_masked(stack, port, "sharma")


def test_an_edit_of_an_amount_is_the_typed_amount_after_confirming(stack):
    ref = "2026_04_001"

    def edit(messages):
        token = next(w for w in question(messages).split() if w.startswith("AMOUNT_"))
        return reply(None, ("update_security", {"ref_id": ref, "amount": token}))

    port = stack.use(Script(edit, drafted))

    body = stack.ask(f"Change the amount of security {ref} to 3 lakh").json()

    assert confirm(stack, body).status_code == 200
    assert int(row(stack, ref)["amount"]) == 300_000
    assert_masked(stack, port, "lakh")


def test_a_new_security_with_new_names_is_masked_and_stored_as_typed(stack):
    def create(messages):
        words = question(messages)
        new = [t for t in words.replace(",", " ").split() if t.startswith("N0")]
        group = next(t for t in words.replace(",", " ").split() if t.startswith("G0"))
        amount = next(t for t in words.replace(",", " ").split() if t.startswith("AMOUNT_"))
        return reply(None, ("create_security", {
            "list": "security_list", "borrower_name": new[0], "borrower_group": group,
            "depositor_name": new[1], "amount": amount, "due_period": 6,
        }))

    port = stack.use(Script(create, drafted))

    body = stack.ask(
        "Add a new security for Tarvik Ombrell in sharma group, from Quenby Lathrop, "
        "2,00,000 for 6 months"
    ).json()

    assert confirm(stack, body).status_code == 200
    saved = next(
        r for r in stack.rows("/api/securities") if r["borrower_name"] == "tarvik ombrell"
    )
    assert int(saved["amount"]) == 200_000
    assert saved["depositor_name"] == "quenby lathrop"
    assert saved["giving_date"] == TODAY.isoformat()
    assert_masked(stack, port, "tarvik", "ombrell", "quenby", "lathrop", "2,00,000")


def test_a_typed_pan_and_a_persons_name_are_both_masked(stack):
    port = stack.use(Script(reply("I can only read securities and deposits.")))

    stack.ask("Is ABCPD1234E the PAN of meera iyer?")

    assert_masked(stack, port, "ABCPD1234E", "meera", "iyer")


# ---- an empty ledger ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        ("query_securities", {"status": "overdue"}),
        ("query_securities", {"status": "overdue", "list": "security_list"}),
        ("get_portfolio_summary", {}),
        ("get_portfolio_summary", {"list": "deposit_list"}),
        ("resolve_entity", {"text": "ravi"}),
    ],
)
def test_an_empty_ledger_is_answered_not_failed(empty, call):
    empty.use(Script(reply(None, call), reply("There is nothing in the ledger.")))

    got = empty.ask("What does ravi owe?")

    assert got.status_code == 200
    assert got.json()["answer"] == "There is nothing in the ledger."


# ---- a ledger whose names are ordinary words ----------------------------------------------------


@pytest.mark.parametrize("group", ["new", "old", "own"])
def test_a_group_called_an_ordinary_word_does_not_stop_every_question(empty, group):
    """The fixed system prompt holds these words. It is the same text for every ledger, so it
    tells the model nothing about this one; refusing it left Ask unusable."""
    created = empty.client.post(
        "/api/securities",
        headers=empty.auth(),
        json={
            "borrower_name": "quillon vexby", "borrower_group": group,
            "depositor_name": "marrow finch", "amount": 4321000,
            "giving_date": date(2026, 12, 1).isoformat(),
            "due_date": date(2027, 6, 1).isoformat(),
        },
    )
    assert created.status_code == 201, created.text
    port = empty.use(Script(
        reply(None, ("query_securities", {"status": "active", "list": "security_list"})),
        lambda m: reply(f"Active: {results(m)[-1]['total_amount']}."),
    ))

    got = empty.ask("What is active?")

    assert got.json()["answer"] == f"Active: {inr(4321000)}."
    assert "quillon" not in port.sent() and "4321000" not in port.sent()


# ---- FinHive locked while a question runs -------------------------------------------------------


def test_a_key_taken_away_mid_question_answers_locked_not_a_server_error(stack):
    """A lock waits only so long for a question under way, then forgets the key."""

    def lock_then_read(messages):
        set_active_key_ring(None)
        return reply(None, ("query_securities", {"status": "overdue"}))

    stack.use(Script(lock_then_read, reply("Never sent.")))
    who = stack.auth()

    got = stack.client.post(URL, json={"question": "What is overdue?"}, headers=who)

    assert (got.status_code, got.json()["code"]) == (423, "key_locked")
