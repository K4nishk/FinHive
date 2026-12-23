"""The first owner, made from the browser (Q208). Once only, and never when an account or a
member of the ledger exists.

The route (`api/routers/auth.py`) decides WHO may ask: the local service, from this PC. This
module decides WHETHER there is anything to make, and makes it on the ledger the service has open.
"""

from __future__ import annotations

import threading
import uuid

from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.infrastructure.auth.local_provider import LocalIdentityProvider
from loan_manager.infrastructure.auth.membership_repo import SqlAlchemyMembershipRepository

NEW_ORG_NAME = "FinHive"
# One per process, not per provider object: two first requests may each have built a provider.
# One process serves the ledger (Q160), so this is enough.
_ONE_AT_A_TIME = threading.Lock()


def is_unclaimed(
    provider: LocalIdentityProvider, memberships: SqlAlchemyMembershipRepository
) -> bool:
    """True when there is neither an account nor a member of the ledger. A ledger with a member
    is someone's, even with the accounts file gone (deleted, or only the ledger was copied)."""
    return not provider.has_accounts() and memberships.org_of_any() is None


def nobody_can_sign_in(
    provider: LocalIdentityProvider, memberships: SqlAlchemyMembershipRepository
) -> bool:
    """True when no member of the ledger has an account here: every sign-in is refused. With
    the ledger claimed, the way back is the account command."""
    return not any(provider.email_of(user_id) for user_id in memberships.user_ids())


def create_first_owner(
    provider: LocalIdentityProvider,
    memberships: SqlAlchemyMembershipRepository,
    email: str,
    password: str,
) -> bool:
    """True when the owner was made. False, with nothing written, when the ledger is claimed.

    The membership is written first: if the ledger refuses it, there is no account. If the account
    cannot be saved, the membership is taken back. Either way the person can try again."""
    joined: list[tuple[str, str]] = []

    def join_the_ledger(user_id: str) -> None:
        org_id = str(uuid.uuid4())
        memberships.add(Membership(user_id, org_id, NEW_ORG_NAME, Role.OWNER, True))
        joined.append((user_id, org_id))

    with _ONE_AT_A_TIME:
        if not is_unclaimed(provider, memberships):
            return False
        try:
            provider.add_account(email, password, before_saving=join_the_ledger)
        except Exception:
            for user_id, org_id in joined:
                memberships.remove(user_id, org_id)
            raise
    return True
