from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from loan_manager.application.interfaces.identity import Membership, Role
from loan_manager.infrastructure.auth.models import MembershipModel


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_membership(row: MembershipModel) -> Membership:
    return Membership(
        user_id=row.user_id,
        org_id=row.org_id,
        org_name=row.org_name,
        role=Role(row.role),
        active=bool(row.active),
    )


class SqlAlchemyMembershipRepository:
    """`memberships` rows. One session per call, so it is safe from any thread."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def for_user(self, user_id: str) -> Membership | None:
        """The user's active membership if there is one, else any row, else None.
        The caller checks `active`."""
        session = self._session_factory()
        try:
            rows = session.scalars(
                select(MembershipModel)
                .where(MembershipModel.user_id == user_id)
                .order_by(MembershipModel.active.desc(), MembershipModel.org_id)
            ).all()
            return _to_membership(rows[0]) if rows else None
        finally:
            session.close()

    def set_role(self, user_id: str, org_id: str, role: Role) -> None:
        session = self._session_factory()
        try:
            row = session.get(MembershipModel, (user_id, org_id))
            if row is None:
                raise LookupError("no such membership")
            row.role = Role(role).value
            row.updated_at = _now()
            session.commit()
        finally:
            session.close()

    def add(self, membership: Membership) -> None:
        """Insert a membership. Refuses a duplicate (user_id, org_id)."""
        session = self._session_factory()
        try:
            if session.get(MembershipModel, (membership.user_id, membership.org_id)) is not None:
                raise ValueError("membership already exists")
            now = _now()
            session.add(
                MembershipModel(
                    user_id=membership.user_id,
                    org_id=membership.org_id,
                    org_name=membership.org_name,
                    role=Role(membership.role).value,
                    active=membership.active,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()
        finally:
            session.close()

    def org_of_any(self) -> tuple[str, str] | None:
        """(org_id, org_name) of the first membership row, for the seed command."""
        session = self._session_factory()
        try:
            row = session.scalars(
                select(MembershipModel).order_by(MembershipModel.created_at)
            ).first()
            return (row.org_id, row.org_name) if row else None
        finally:
            session.close()
