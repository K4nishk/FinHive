"""The `memberships` table: the app's own record of WHAT a signed-in person may do.

The role is stored here and nowhere else. A token, a request field or a model
reply never carries a role the server believes (ARB D-19 item 7, OWASP ASI03).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column

from finhive_app.infrastructure.database.models import Base


class MembershipModel(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'bookkeeper', 'owner')", name="ck_memberships_role"),
    )

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    org_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # Sign-in at an outside service (Alembic 0022, Q230); the local accounts file has its own.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    signed_in_after: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # Unix seconds


class RefreshTokenModel(Base):
    """Local provider refresh tokens. Only the SHA-256 of a token is stored.
    `used_at` (Unix seconds) is set once, by `UPDATE ... WHERE used_at IS NULL`."""

    __tablename__ = "refresh_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False)
    used_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
