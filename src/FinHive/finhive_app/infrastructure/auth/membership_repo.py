from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from finhive_app.application.interfaces.identity import Membership, Role
from finhive_app.infrastructure.auth.models import MembershipModel


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _to_membership(row: MembershipModel) -> Membership:
    return Membership(
        user_id=row.user_id,
        org_id=row.org_id,
        org_name=row.org_name,
        role=Role(row.role),
        active=bool(row.active),
        must_change_password=bool(row.must_change_password),
        signed_in_after=row.signed_in_after,
    )


class SqlAlchemyMembershipRepository:
    """`memberships` rows. One session per call, so it is safe from any thread."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def for_user(self, user_id: str) -> Membership | None:
        """The user's membership, or None. One row per user until multi-org exists:
        a user with several rows gets None (fail closed), never a pick among them."""
        session = self._session_factory()
        try:
            rows = session.scalars(
                select(MembershipModel).where(MembershipModel.user_id == user_id)
            ).all()
            return _to_membership(rows[0]) if len(rows) == 1 else None
        finally:
            session.close()

    def members_of(self, org_id: str) -> list[Membership]:
        """Every membership of `org_id`, oldest first (lane W-ACCT: the owner's Team section)."""
        session = self._session_factory()
        try:
            rows = session.scalars(
                select(MembershipModel)
                .where(MembershipModel.org_id == org_id)
                .order_by(MembershipModel.created_at, MembershipModel.user_id)
            ).all()
            return [_to_membership(row) for row in rows]
        finally:
            session.close()

    def _set(self, user_id: str, org_id: str, column: str, value: object) -> None:
        session = self._session_factory()
        try:
            row = session.get(MembershipModel, (user_id, org_id))
            if row is None:
                raise LookupError("no such membership")
            setattr(row, column, value)
            row.updated_at = _now()
            session.commit()
        finally:
            session.close()

    def set_role(self, user_id: str, org_id: str, role: Role) -> None:
        self._set(user_id, org_id, "role", Role(role).value)

    def set_active(self, user_id: str, org_id: str, active: bool) -> None:
        self._set(user_id, org_id, "active", active)

    def set_must_change(self, user_id: str, org_id: str, value: bool) -> None:
        self._set(user_id, org_id, "must_change_password", value)

    def set_signed_in_after(self, user_id: str, org_id: str, when: int | None) -> None:
        """Unix seconds: access tokens issued before `when` are refused. None: no limit."""
        self._set(user_id, org_id, "signed_in_after", when)

    def add(self, membership: Membership) -> None:
        """Insert a membership. Refuses a duplicate (user_id, org_id)."""
        session = self._session_factory()
        try:
            if session.scalars(
                select(MembershipModel).where(MembershipModel.user_id == membership.user_id)
            ).first():
                raise ValueError("user already has a membership")
            now = _now()
            session.add(
                MembershipModel(
                    user_id=membership.user_id,
                    org_id=membership.org_id,
                    org_name=membership.org_name,
                    role=Role(membership.role).value,
                    active=membership.active,
                    must_change_password=membership.must_change_password,
                    signed_in_after=membership.signed_in_after,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()
        finally:
            session.close()

    def remove(self, user_id: str, org_id: str) -> bool:
        """Delete a membership (lane AUTHENV: the `add_member --remove` command). True when a
        row was there. The person's sign-in account is not touched: they get 403 no_membership."""
        session = self._session_factory()
        try:
            row = session.get(MembershipModel, (user_id, org_id))
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True
        finally:
            session.close()

    def user_ids(self) -> list[str]:
        """The user id of every membership, whatever the organisation."""
        session = self._session_factory()
        try:
            return list(session.scalars(select(MembershipModel.user_id)).all())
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
