"""Create the three local accounts and their memberships.

    python -m loan_manager.infrastructure.auth.seed [--org-name NAME]

Asks for each password at the prompt. There is no default password. Existing
accounts are left alone, and no second owner is made when the ledger has one (the
owner made in the browser, Q208). The ledger is the one `FINHIVE_DB_PATH` selects.
Close FinHive first: the command holds the same one-at-a-time slot (Q160).
"""

from __future__ import annotations

import argparse
import getpass
import sys
import uuid
from collections.abc import Callable
from pathlib import Path

from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.infrastructure.auth.local_provider import (
    MIN_PASSWORD_LENGTH,
    LocalIdentityProvider,
)
from loan_manager.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository

ACCOUNTS: tuple[tuple[Role, str], ...] = (
    (Role.OWNER, "owner@finhive.local"),
    (Role.BOOKKEEPER, "bookkeeper@finhive.local"),
    (Role.VIEWER, "viewer@finhive.local"),
)


def seed(
    provider: LocalIdentityProvider,
    memberships: SqlAlchemyMembershipRepository,
    ask_password: Callable[[str], str],
    org_name: str = "FinHive",
    out: Callable[[str], None] = print,
) -> list[str]:
    """Returns the emails created. `ask_password(prompt)` returns a password."""
    existing = memberships.org_of_any()
    org_id, org_name = existing if existing else (str(uuid.uuid4()), org_name)
    # An owner made in the browser (Q208) has an address of their own: ask for no second one.
    has_owner = any(
        m.role is Role.OWNER and m.active and provider.email_of(m.user_id)
        for m in memberships.members_of(org_id)
    )
    created: list[str] = []
    for role, email in ACCOUNTS:
        existing_id = provider.user_id_for(email)
        if existing_id is not None:
            # The accounts file lives under DATA_DIR but memberships follow the
            # ledger (FINHIVE_DB_PATH): a second ledger may lack the membership.
            if memberships.for_user(existing_id) is None:
                memberships.add(Membership(existing_id, org_id, org_name, role, True))
                out(f"{email}: exists, membership added as {role.value}")
            else:
                out(f"{email}: exists, skipped")
            continue
        if role is Role.OWNER and has_owner:
            out(f"{email}: the ledger has an owner, skipped")
            continue
        while True:
            password = ask_password(f"Password for {email} ({role.value}): ")
            if len(password) < MIN_PASSWORD_LENGTH:
                out(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
                continue
            if ask_password("Again: ") != password:
                out("The two did not match.")
                continue
            break
        user_id = provider.add_account(email, password)
        memberships.add(Membership(user_id, org_id, org_name, role, True))
        created.append(email)
        out(f"{email}: created as {role.value}")
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--org-name", default="FinHive")
    args = parser.parse_args(argv)

    from loan_manager import config
    from loan_manager.infrastructure import single_instance

    # It looks for an owner once and then waits at a prompt, so nothing else may be running.
    try:
        slot = single_instance.claim(config.DATA_DIR)
    except single_instance.AlreadyOpenError:
        print(f"{single_instance.ALREADY_OPEN}\n{CLOSE_FIRST}", file=sys.stderr)
        return 1
    try:
        _run(args.org_name)
    finally:
        slot.release()
    return 0


CLOSE_FIRST = "Close FinHive first, then run the account command again."


def _run(org_name: str) -> None:
    from sqlalchemy.orm import sessionmaker

    from loan_manager import config
    from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
    from loan_manager.infrastructure.auth.accounts_home import accounts_data_dir
    from loan_manager.infrastructure.database.session import create_sqlite_engine

    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    engine = create_sqlite_engine(Path(config.DB_PATH))
    upgrade_to_head(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    repo = SqlAlchemyMembershipRepository(sessions)
    provider = LocalIdentityProvider(accounts_data_dir(sessions) / "auth", sessions)
    seed(provider, repo, getpass.getpass, org_name=org_name)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
