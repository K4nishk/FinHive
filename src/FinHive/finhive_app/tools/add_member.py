"""Members and roles by command: `python -m finhive_app.tools.add_member` (lane AUTHENV, H-Q5).

    add_member --user-id <uuid> --role owner|bookkeeper|viewer [--email <e>] [--org-name <name>]
    add_member --list
    add_member --remove --user-id <uuid>

On the configured database (`FINHIVE_DATABASE_URL`, else the SQLite ledger). Roles live in the
`memberships` table and nowhere else: Supabase's own `role` claim is ignored (H-Q5).

The owner makes each person in the Supabase dashboard (sign-ups are off), copies the person's
**User UID** from the Users page, and runs this command with it. The command takes the id from
`--user-id` and never looks it up. The look-up would need Supabase's admin API, hence a
service-role key in the command's environment: that key opens every user and every project
setting, and the dashboard shows the same id for nothing. So the simpler choice is also the safe
one: this command never reads that key. (The service may hold it, `SUPABASE_SECRET_KEY`, for "Add a
member" and "Reset password" on the Team screen; it is optional.) `--email` is only a label that the
command prints back for the owner to check; the ledger does not store it (the table has no such
column), so it prints no address that it was not given.

The first member makes the organisation (a new random id; `--org-name`, default "FinHive") and
must be an owner; later members join it. It is a command to run by hand or as a one-off in the
owner's own shell, never as a Cloud Run job (a job could run twice, and its output, which names
the ids it was given, goes to the project's logs). Adding someone who is already a member changes
their role. `--remove` deletes the membership: the person's next call is 403 `no_membership`
(their Supabase account stays; disable it in the dashboard). The last owner cannot be removed or
demoted. Every refusal is one fixed
sentence on stderr that names no id, address, URL or driver text (rule 9).
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from collections.abc import Mapping, Sequence

from finhive_app import config
from finhive_app.application.interfaces.identity import Membership, Role

DEFAULT_ORG_NAME = "FinHive"
MAX_ORG_NAME = 200  # the column's width

NEEDS_USER_ID = "Give the person's id with --user-id (the User UID in the Supabase dashboard)."
NEEDS_ROLE = "Give a role with --role: owner, bookkeeper or viewer."
BAD_USER_ID = (
    "--user-id must be the person's User UID: a UUID such as 123e4567-e89b-12d3-a456-426614174000."
)
BAD_ROLE = "That is not a role: use owner, bookkeeper or viewer."
BAD_ORG_NAME = f"--org-name must be 1 to {MAX_ORG_NAME} characters."
ONE_ACTION = "Use one of: add (--user-id and --role), --list, or --remove (--user-id)."
NOT_OPENED = "Cannot open the ledger database. Nothing was changed."
NOT_UPGRADED = (
    "The ledger is not up to date yet: run python -m finhive_app.tools.upgrade_ledger "
    "first. Nothing was changed."
)
BUSY = "Another process is bringing the ledger up to date. Try again in a minute."
NOT_A_MEMBER = "That user is not a member. Nothing was changed."
LAST_OWNER = "That would leave no owner: make another person an owner first. Nothing was changed."
INACTIVE = (
    "That user's membership is switched off. Remove it with --remove, then add it again. "
    "Nothing was changed."
)
NO_ORG = "There are no members yet."
FIRST_MUST_OWN = (
    "The first member must be an owner: add this person with --role owner, then add the others. "
    "Nothing was changed."
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m finhive_app.tools.add_member",
        description="Add a person, change a role, list members or remove a person.",
    )
    parser.add_argument("--user-id", help="the person's Supabase User UID (a UUID)")
    parser.add_argument("--role", help="owner, bookkeeper or viewer")
    parser.add_argument("--email", help="a label, printed back; it is not stored")
    parser.add_argument("--org-name", default=DEFAULT_ORG_NAME, help="used only to make the org")
    parser.add_argument("--list", action="store_true", help="list the members")
    parser.add_argument("--remove", action="store_true", help="remove a membership")
    return parser


def _say(text: str) -> None:
    print(text)


def _refuse(sentence: str) -> int:
    print(sentence, file=sys.stderr)
    return 1


def _clean_user_id(raw: str | None) -> str | None:
    """The canonical lower-case UUID, or None."""
    try:
        return str(uuid.UUID((raw or "").strip()))
    except ValueError:
        return None


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = _parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    env = os.environ if env is None else env

    # Everything that can be wrong with the arguments is refused before the database is opened.
    if args.list and (args.remove or args.user_id or args.role):
        return _refuse(ONE_ACTION)
    user_id = None
    role = None
    if not args.list:
        if args.user_id is None or not args.user_id.strip():
            return _refuse(NEEDS_USER_ID)
        user_id = _clean_user_id(args.user_id)
        if user_id is None:
            return _refuse(BAD_USER_ID)
        if args.remove:
            if args.role:
                return _refuse(ONE_ACTION)
        else:
            if not args.role:
                return _refuse(NEEDS_ROLE)
            try:
                role = Role(args.role.strip().lower())
            except ValueError:
                return _refuse(BAD_ROLE)
    org_name = args.org_name.strip()
    if not 1 <= len(org_name) <= MAX_ORG_NAME:
        return _refuse(BAD_ORG_NAME)

    from finhive_app.infrastructure.database.database_url import (
        DatabaseUrlError,
        create_database_engine,
        resolve_database_url,
    )

    try:
        url = resolve_database_url(env, sqlite_path=config.DB_PATH)
    except DatabaseUrlError as exc:  # a fixed sentence: it never quotes the setting
        return _refuse(f"Cannot open the ledger: {exc}.")
    try:
        engine = create_database_engine(url)
    except Exception:  # noqa: BLE001 - the driver's text names the host and the user
        return _refuse(NOT_OPENED)
    try:
        return _run(engine, args, user_id, role, org_name)
    finally:
        engine.dispose()


def _run(engine, args, user_id: str | None, role: Role | None, org_name: str) -> int:
    from sqlalchemy import inspect
    from sqlalchemy.orm import sessionmaker

    from finhive_app.infrastructure.alembic_migrations import (
        LedgerUpgradeBusyError,
        ledger_upgrade_lock,
    )
    from finhive_app.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository

    try:
        found = inspect(engine)
        if not found.has_table("memberships") or "signed_in_after" not in {
            column["name"] for column in found.get_columns("memberships")
        }:
            return _refuse(NOT_UPGRADED)
        repo = SqlAlchemyMembershipRepository(sessionmaker(bind=engine, expire_on_commit=False))
        # The same lock the upgrade takes: two first members at once would make two organisations.
        with ledger_upgrade_lock(engine):
            if args.list:
                return _list(repo)
            if args.remove:
                return _remove(repo, user_id)
            return _add(repo, user_id, role, org_name, args.email)
    except LedgerUpgradeBusyError:
        return _refuse(BUSY)
    except Exception as exc:  # noqa: BLE001 - the type only: the text can carry a host or an id
        return _refuse(f"Cannot finish: failed ({type(exc).__name__}). Nothing was changed.")


def _list(repo) -> int:
    org = repo.org_of_any()
    if org is None:
        _say(NO_ORG)
        return 0
    members = repo.members_of(org[0])
    _say(f"{len(members)} member(s) of {org[1]}:")
    for member in members:
        state = "" if member.active else "  (switched off)"
        _say(f"  {member.user_id}  {member.role.value}{state}")
    return 0


def _owners(members: list[Membership]) -> int:
    return sum(1 for m in members if m.role is Role.OWNER and m.active)


def _remove(repo, user_id: str) -> int:
    org = repo.org_of_any()
    members = repo.members_of(org[0]) if org else []
    current = next((m for m in members if m.user_id == user_id), None)
    if current is None:
        return _refuse(NOT_A_MEMBER)
    if current.role is Role.OWNER and current.active and _owners(members) == 1:
        return _refuse(LAST_OWNER)
    repo.remove(user_id, current.org_id)
    _say(
        "Removed the membership. The person's next call is refused (403 no_membership). "
        "Their Supabase account is untouched: disable it in the dashboard if they must not "
        "sign in at all."
    )
    return 0


def _add(repo, user_id: str, role: Role, org_name: str, email: str | None) -> int:
    who = email.strip() if email and email.strip() else "the user"
    org = repo.org_of_any()
    if org is None:
        if role is not Role.OWNER:  # C3 N7: an organisation with no owner could not be managed
            return _refuse(FIRST_MUST_OWN)
        org = (str(uuid.uuid4()), org_name)
        _say(f"Made the organisation {org[1]}.")
    members = repo.members_of(org[0])
    current = next((m for m in members if m.user_id == user_id), None)
    if current is None:
        repo.add(Membership(user_id, org[0], org[1], role, True))
        _say(f"Added {who} as {role.value}.")
        return 0
    if not current.active:
        return _refuse(INACTIVE)
    if current.role is role:
        _say(f"{who} is already {role.value}. Nothing changed.")
        return 0
    if current.role is Role.OWNER and _owners(members) == 1:
        return _refuse(LAST_OWNER)
    repo.set_role(user_id, org[0], role)
    _say(f"Changed {who} from {current.role.value} to {role.value}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
