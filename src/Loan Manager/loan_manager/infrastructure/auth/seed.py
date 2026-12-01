"""Create the three local accounts and their memberships.

    python -m loan_manager.infrastructure.auth.seed [--org-name NAME]

Asks for each password at the prompt. There is no default password. Existing
accounts are left alone. The ledger is the one `FINHIVE_DB_PATH` selects.
"""

from __future__ import annotations

import argparse
import getpass
import uuid
from collections.abc import Callable
from pathlib import Path

from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider
from loan_manager.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository

MIN_PASSWORD_LENGTH = 12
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
    created: list[str] = []
    for role, email in ACCOUNTS:
        if provider._find(email) is not None:
            out(f"{email}: exists, skipped")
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

    from sqlalchemy.orm import sessionmaker

    from loan_manager import config
    from loan_manager.infrastructure.alembic_migrations import upgrade_to_head
    from loan_manager.infrastructure.database.session import create_sqlite_engine

    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    engine = create_sqlite_engine(Path(config.DB_PATH))
    upgrade_to_head(engine)
    repo = SqlAlchemyMembershipRepository(sessionmaker(bind=engine, expire_on_commit=False))
    provider = LocalIdentityProvider(Path(config.DATA_DIR) / "auth")
    seed(provider, repo, getpass.getpass, org_name=args.org_name)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
