"""Take the ledger's write lock on a unit of work, when it has one (wave 3, lane W-L)."""

from __future__ import annotations


def lock_for_write(uow) -> None:
    """`uow.lock_for_write()`, if the unit of work offers it. A hand-written test double that
    does not (the agent's `FakeUnitOfWork`) has no lock to take and runs as it always did."""
    take = getattr(uow, "lock_for_write", None)
    if take is not None:
        take()
