"""Members and roles by command (lane AUTHENV item 2, H-Q5): `finhive_app.tools.add_member`.

Runs on SQLite, and on Postgres when `FINHIVE_TEST_POSTGRES_URL` is set (the suite's own ledger
fixture sets `FINHIVE_DATABASE_URL`, as the hosted service has it). The command is called as a
function with an argument list; the ledger is the one the environment names.
"""

from __future__ import annotations

import uuid

import pytest
from finhive_app import config
from finhive_app.application.interfaces.identity import Role
from finhive_app.container import Container
from finhive_app.infrastructure.auth.models import MembershipModel
from finhive_app.infrastructure.database.session import DatabaseSession
from finhive_app.tools import add_member
from sqlalchemy import select
from sqlalchemy.orm import Session

OWNER = "11111111-1111-4111-8111-111111111111"
BOOK = "22222222-2222-4222-8222-222222222222"
VIEW = "33333333-3333-4333-8333-333333333333"
EMAIL = "someone.leaky@example.test"
OTHER_EMAIL = "other.leaky@example.test"


@pytest.fixture
def ledger():
    """An upgraded ledger with no member in it."""
    DatabaseSession.initialize(config.DB_PATH)
    container = Container()
    container.memberships()  # runs the Alembic upgrade: the `memberships` table exists
    yield container
    container.shutdown()


def _rows() -> list[tuple[str, str, str, bool]]:
    with Session(DatabaseSession.get_engine()) as session:
        rows = session.scalars(select(MembershipModel).order_by(MembershipModel.user_id)).all()
        return [(r.user_id, r.org_id, r.role, bool(r.active)) for r in rows]


def _run(capsys, *argv: str) -> tuple[int, str, str]:
    code = add_member.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _add(capsys, user_id: str, role: str, *extra: str) -> tuple[int, str, str]:
    return _run(capsys, "--user-id", user_id, "--role", role, *extra)


def test_the_first_member_makes_the_organisation(ledger, capsys) -> None:
    code, out, err = _add(capsys, OWNER, "owner", "--email", EMAIL, "--org-name", "Pilot Co")
    assert code == 0 and err == ""
    assert "Made the organisation Pilot Co" in out and f"Added {EMAIL} as owner" in out
    [(user_id, org_id, role, active)] = _rows()
    assert (user_id, role, active) == (OWNER, "owner", True)
    assert str(uuid.UUID(org_id)) == org_id  # made by the command: no hand-made id
    assert ledger.memberships().for_user(OWNER).org_name == "Pilot Co"


@pytest.mark.parametrize("role", ["bookkeeper", "viewer"])
def test_the_first_member_must_be_an_owner(ledger, capsys, role) -> None:
    code, out, err = _add(capsys, BOOK, role)
    assert (code, out) == (1, "") and err == add_member.FIRST_MUST_OWN + "\n"
    assert _rows() == []  # no organisation was made either
    assert _add(capsys, OWNER, "owner")[0] == 0
    assert _add(capsys, BOOK, role)[0] == 0  # after an owner exists, anyone may join


def test_two_first_members_at_once_make_one_organisation(ledger, monkeypatch, capsys) -> None:
    """C3 N6: the upgrade lock around the command is what stops two organisations. Each thread is
    held, once it has seen "no members yet", until the other has seen the same, so that without
    the lock both make an organisation. With it the second cannot get in until the first is done
    (the held thread gives up the wait after a second and goes on)."""
    import contextlib
    import threading

    from finhive_app.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository

    meet = threading.Barrier(2)
    real = SqlAlchemyMembershipRepository.org_of_any

    def org_of_any(self):
        found = real(self)
        if found is None:
            with contextlib.suppress(threading.BrokenBarrierError):
                meet.wait(timeout=1.0)
        return found

    monkeypatch.setattr(SqlAlchemyMembershipRepository, "org_of_any", org_of_any)
    codes: list[int] = []

    def run(user_id: str) -> None:
        codes.append(add_member.main(["--user-id", user_id, "--role", "owner"]))

    threads = [threading.Thread(target=run, args=(u,)) for u in (OWNER, BOOK)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    capsys.readouterr()
    assert codes == [0, 0]
    rows = _rows()
    assert len(rows) == 2
    assert len({r[1] for r in rows}) == 1, "two first members made two organisations"


def test_a_second_member_joins_the_same_organisation(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    code, out, _ = _add(capsys, BOOK, "bookkeeper", "--org-name", "Ignored Name")
    assert code == 0 and "Made the organisation" not in out
    rows = _rows()
    assert {r[1] for r in rows} == {rows[0][1]} and len(rows) == 2
    assert ledger.memberships().for_user(BOOK).org_name == "FinHive"  # the first member's org


def test_a_role_change_updates_the_row_and_says_so(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    _add(capsys, BOOK, "viewer")
    code, out, _ = _add(capsys, BOOK, "Bookkeeper", "--email", EMAIL)
    assert code == 0 and f"Changed {EMAIL} from viewer to bookkeeper" in out
    assert ledger.memberships().for_user(BOOK).role is Role.BOOKKEEPER
    again, said, _ = _add(capsys, BOOK, "bookkeeper")
    assert again == 0 and "already bookkeeper" in said
    assert len(_rows()) == 2


def test_the_user_id_is_stored_in_its_canonical_lower_case_form(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    _add(capsys, " " + BOOK.upper() + " ", "viewer")
    assert BOOK in {r[0] for r in _rows()}


def test_remove_deletes_the_membership_and_the_next_lookup_finds_none(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    _add(capsys, VIEW, "viewer")
    code, out, err = _run(capsys, "--remove", "--user-id", VIEW)
    assert code == 0 and err == "" and "Removed" in out and "no_membership" in out
    assert ledger.memberships().for_user(VIEW) is None
    assert [r[0] for r in _rows()] == [OWNER]


def test_removing_someone_who_is_not_a_member_changes_nothing(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    code, out, err = _run(capsys, "--remove", "--user-id", VIEW)
    assert (code, out, err) == (1, "", add_member.NOT_A_MEMBER + "\n")
    assert len(_rows()) == 1


def test_the_last_owner_cannot_be_removed_or_demoted(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    _add(capsys, BOOK, "bookkeeper")
    for argv in (("--remove", "--user-id", OWNER), ("--user-id", OWNER, "--role", "viewer")):
        code, out, err = _run(capsys, *argv)
        assert (code, out) == (1, "") and err == add_member.LAST_OWNER + "\n"
    assert ledger.memberships().for_user(OWNER).role is Role.OWNER
    _add(capsys, BOOK, "owner")  # a second owner: now the first may step down
    code, _, _ = _add(capsys, OWNER, "viewer")
    assert code == 0 and ledger.memberships().for_user(OWNER).role is Role.VIEWER


def test_a_bad_role_is_refused_and_writes_nothing(ledger, capsys) -> None:
    code, out, err = _add(capsys, OWNER, "superuser")
    assert (code, out, err) == (1, "", add_member.BAD_ROLE + "\n")
    assert _rows() == []


@pytest.mark.parametrize(
    ("argv", "sentence"),
    [
        (("--role", "owner"), add_member.NEEDS_USER_ID),
        (("--user-id", OWNER), add_member.NEEDS_ROLE),
        (("--user-id", EMAIL, "--role", "owner"), add_member.BAD_USER_ID),
        (("--user-id", "not-a-uuid", "--role", "owner"), add_member.BAD_USER_ID),
        (("--remove",), add_member.NEEDS_USER_ID),
        (("--remove", "--user-id", OWNER, "--role", "owner"), add_member.ONE_ACTION),
        (("--list", "--remove"), add_member.ONE_ACTION),
        (("--list", "--user-id", OWNER), add_member.ONE_ACTION),
        (("--user-id", OWNER, "--role", "owner", "--org-name", " "), add_member.BAD_ORG_NAME),
    ],
)
def test_a_bad_command_line_is_one_sentence_and_changes_nothing(
    ledger, capsys, argv, sentence
) -> None:
    code, out, err = _run(capsys, *argv)
    assert (code, out, err) == (1, "", sentence + "\n")
    assert EMAIL not in err and _rows() == []


def test_list_shows_ids_and_roles_but_no_address(ledger, capsys) -> None:
    code, out, _ = _run(capsys, "--list")
    assert code == 0 and add_member.NO_ORG in out
    _add(capsys, OWNER, "owner", "--email", EMAIL)
    _add(capsys, BOOK, "bookkeeper", "--email", OTHER_EMAIL)
    code, out, err = _run(capsys, "--list")
    assert code == 0 and err == ""
    assert "2 member(s)" in out
    assert f"{OWNER}  owner" in out and f"{BOOK}  bookkeeper" in out
    assert "@" not in out and "leaky" not in out  # no address was stored, so none is printed


def test_the_email_is_printed_back_only_when_given_and_never_stored(ledger, capsys) -> None:
    _, out, _ = _add(capsys, OWNER, "owner", "--email", EMAIL)
    _, other, err = _add(capsys, BOOK, "viewer")
    assert EMAIL in out and "@" not in other and "@" not in err
    stored = " ".join(" ".join(map(str, row)) for row in _rows())
    assert "@" not in stored and "leaky" not in stored


def test_a_switched_off_membership_is_not_silently_changed(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    _add(capsys, BOOK, "viewer")
    with Session(DatabaseSession.get_engine()) as session:
        session.get(MembershipModel, (BOOK, _rows()[0][1])).active = False
        session.commit()
    code, out, err = _add(capsys, BOOK, "owner")
    assert (code, out, err) == (1, "", add_member.INACTIVE + "\n")
    assert dict((r[0], r[2]) for r in _rows())[BOOK] == "viewer"
    _, listed, _ = _run(capsys, "--list")
    assert "(switched off)" in listed


def test_a_ledger_that_is_not_upgraded_is_refused_without_making_tables(capsys) -> None:
    DatabaseSession.initialize(config.DB_PATH)
    engine = DatabaseSession.get_engine()
    from sqlalchemy import inspect, text

    with engine.begin() as conn:
        if inspect(conn).has_table("memberships"):
            conn.execute(text("DROP TABLE memberships"))
    code, out, err = _add(capsys, OWNER, "owner")
    assert (code, out, err) == (1, "", add_member.NOT_UPGRADED + "\n")
    assert not inspect(engine).has_table("memberships")


def test_a_ledger_from_before_the_newest_columns_is_refused_with_the_same_words(ledger, capsys) -> None:
    _add(capsys, OWNER, "owner")
    from sqlalchemy import text

    with DatabaseSession.get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE memberships DROP COLUMN signed_in_after"))
    assert _run(capsys, "--list") == (1, "", add_member.NOT_UPGRADED + "\n")


def test_a_database_that_cannot_be_opened_names_nothing(monkeypatch, capsys) -> None:
    unreachable = "postgresql://leaky_user:leaky_pw@127.0.0.1:47111/leaky_db?connect_timeout=2"
    monkeypatch.setenv(config.DATABASE_URL_ENV, unreachable)
    code, out, err = _add(capsys, OWNER, "owner")
    assert code == 1 and out == ""
    for leak in ("leaky_user", "leaky_pw", "leaky_db", "127.0.0.1", "47111", OWNER):
        assert leak not in err
    assert err.strip().startswith(("Cannot finish: failed (", add_member.NOT_OPENED))


def test_a_url_that_is_not_a_database_url_is_refused_without_quoting_it(
    monkeypatch, capsys
) -> None:
    monkeypatch.setenv(config.DATABASE_URL_ENV, "mysql://leaky_user:leaky_pw@host/db")
    code, out, err = _add(capsys, OWNER, "owner")
    assert code == 1 and out == "" and "leaky" not in err and "FINHIVE_DATABASE_URL" in err
