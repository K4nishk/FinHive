"""The first owner, made from the browser (Q208). Once only, and never when an account exists.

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


def create_first_owner(
    provider: LocalIdentityProvider,
    memberships: SqlAlchemyMembershipRepository,
    email: str,
    password: str,
) -> bool:
    """True when the owner was made. False, with nothing written, when an account exists.

    The membership is written first: if the ledger refuses it, there is no account and the person
    can try again. It joins the organisation the ledger already has, so its rows stay in sight."""

    def join_the_ledger(user_id: str) -> None:
        existing = memberships.org_of_any()
        org_id, org_name = existing if existing else (str(uuid.uuid4()), NEW_ORG_NAME)
        memberships.add(Membership(user_id, org_id, org_name, Role.OWNER, True))

    with _ONE_AT_A_TIME:
        if provider.has_accounts():
            return False
        provider.add_account(email, password, before_saving=join_the_ledger)
    return True
