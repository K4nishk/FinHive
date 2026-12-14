"""The local IdentityProvider: three accounts, argon2id hashes, self-signed JWTs.

Tokens carry the claims Supabase issues (sub, email, aud, exp, iat, iss), so
`verify` returns the same `VerifiedIdentity` as the Supabase provider. A `role`
claim is written to mirror Supabase ("authenticated") and is never read.

On the owner's own machine these passwords are not a security boundary (D-19).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from loan_manager.application.interfaces.identity import (
    IdentityError,
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
    TokenExpiredError,
    VerifiedIdentity,
)
from loan_manager.infrastructure.auth.models import RefreshTokenModel
from loan_manager.infrastructure.logging.logger import get_logger
from loan_manager.infrastructure.security import windows_acl

logger = get_logger(__name__)

ISSUER = "local"
AUDIENCE = "authenticated"
ACCESS_TTL_S = 60 * 60
REFRESH_TTL_S = 30 * 24 * 60 * 60
REUSE_GRACE_S = 10  # a reuse this soon after rotation gets a fresh pair, as Supabase does
MIN_PASSWORD_LENGTH = 12
_ALGORITHM = "HS256"
_hasher = PasswordHasher()  # argon2id by default
# Verified against when the email is unknown, so both failures take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def _write_private(path: Path, data: str) -> None:
    """Write `data` with owner-only permissions (mkstemp is 0600), then rename."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(data)
        # Restricted before it takes its name, so the accounts file (the argon2 hashes) is never
        # readable by another Windows user, not even for an instant (#105, Q18).
        windows_acl.restrict_to_current_user(Path(tmp), directory=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LocalIdentityProvider:
    name = "local"

    def __init__(
        self,
        auth_dir: Path,
        session_factory: Callable[[], Session],
        now: Callable[[], float] = time.time,
    ) -> None:
        """`session_factory` opens a session on the ledger (the `refresh_tokens`
        table, from Alembic revision 0002)."""
        self._dir = Path(auth_dir)
        self._sessions = session_factory
        self._now = now
        self._lock = threading.Lock()
        self._key: bytes | None = None

    @property
    def accounts_file(self) -> Path:
        return self._dir / "accounts.json"

    @property
    def _key_file(self) -> Path:
        return self._dir / "signing.key"

    def _ensure_dir(self) -> None:
        """Make the folder and restrict it to the current Windows user, EVERY time (Q92): a
        folder made by an older version, or copied in, keeps its inherited access until a start
        fixes it. Only a folder made just now is removed when that fails (it is empty); an
        existing one is left as it is and the error goes on up."""
        created = not self._dir.exists()
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            windows_acl.restrict_to_current_user(self._dir, directory=True)
        except windows_acl.KeyAccessError:
            if created:
                with contextlib.suppress(OSError):
                    self._dir.rmdir()
            raise

    def _load(self, path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default

    def _signing_key(self) -> bytes:
        """Load the key, creating it once. Creation is under the lock and links a
        fully written 0600 temp file into place, which fails if the file exists, so
        two processes never overwrite or half-read each other's key."""
        if self._key is not None:
            return self._key
        with self._lock:
            if self._key is None:
                try:
                    self._ensure_dir()  # restricts the folder before any key byte exists
                    if not self._key_file.exists():
                        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix="signing.key.")
                        try:
                            with os.fdopen(fd, "w") as handle:
                                handle.write(secrets.token_hex(32))
                            # Restricted BEFORE `os.link` publishes it: the access list belongs
                            # to the file, so the key has it from its first instant. Nothing is
                            # restricted or removed after the link, which may have found a key
                            # another launch published (review S6).
                            windows_acl.restrict_to_current_user(Path(tmp), directory=False)
                            with contextlib.suppress(FileExistsError):
                                os.link(tmp, self._key_file)
                        finally:
                            Path(tmp).unlink(missing_ok=True)
                    else:
                        # Q92: an existing key, and the accounts file beside it, are restricted
                        # on every start. A failure refuses the key; it never deletes it.
                        windows_acl.restrict_to_current_user(self._key_file, directory=False)
                        if self.accounts_file.exists():
                            windows_acl.restrict_to_current_user(
                                self.accounts_file, directory=False
                            )
                    key = bytes.fromhex(self._key_file.read_text(encoding="utf-8").strip())
                except windows_acl.KeyAccessError:
                    # No path and no exception text on the line (rule 9).
                    logger.error("signing key not used: its access could not be restricted")
                    raise InvalidTokenError("signing key unavailable") from None
                except (OSError, ValueError):
                    raise InvalidTokenError("signing key unavailable") from None
                if len(key) < 32:
                    raise InvalidTokenError("signing key unavailable")
                self._key = key
        return self._key

    # --- accounts (the seed command uses these) ---------------------------------
    def add_account(self, email: str, password: str) -> str:
        """Create an account and return its user id. Refuses a duplicate email, an
        empty password and a short one."""
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
        email = email.strip().lower()
        with self._lock:
            self._ensure_dir()
            accounts = self._load(self.accounts_file, {"accounts": []})
            if any(a["email"] == email for a in accounts["accounts"]):
                raise ValueError("account already exists")
            user_id = str(uuid.uuid4())
            accounts["accounts"].append(
                {"user_id": user_id, "email": email, "password_hash": _hasher.hash(password)}
            )
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))
            return user_id

    def _find(self, email: str) -> dict | None:
        email = email.strip().lower()
        for account in self._load(self.accounts_file, {"accounts": []})["accounts"]:
            if account["email"] == email:
                return account
        return None

    def user_id_for(self, email: str) -> str | None:
        account = self._find(email)
        return account["user_id"] if account else None

    # --- tokens ---------------------------------------------------------------
    def _issue(self, session: Session, account: dict) -> SessionTokens:
        now = int(self._now())
        expires_at = now + ACCESS_TTL_S
        access = jwt.encode(
            {
                "sub": account["user_id"],
                "email": account["email"],
                "aud": AUDIENCE,
                "iss": ISSUER,
                "iat": now,
                "exp": expires_at,
                "role": "authenticated",
            },
            self._signing_key(),
            algorithm=_ALGORITHM,
        )
        refresh = secrets.token_urlsafe(32)
        session.execute(delete(RefreshTokenModel).where(RefreshTokenModel.expires_at <= now))
        session.add(
            RefreshTokenModel(
                token_hash=_digest(refresh),
                user_id=account["user_id"],
                expires_at=now + REFRESH_TTL_S,
                used_at=None,
            )
        )
        session.commit()
        return SessionTokens(access_token=access, refresh_token=refresh, expires_at=expires_at)

    # --- IdentityProvider ------------------------------------------------------
    def sign_in(self, email: str, password: str) -> SessionTokens:
        account = self._find(email)
        try:
            _hasher.verify(account["password_hash"] if account else _DUMMY_HASH, password)
        except (VerificationError, InvalidHashError):
            raise InvalidCredentialsError("invalid credentials") from None
        if account is None:  # pragma: no cover - only if the dummy hash matched
            raise InvalidCredentialsError("invalid credentials")
        session = self._sessions()
        try:
            return self._issue(session, account)
        finally:
            session.close()

    def refresh(self, refresh_token: str) -> SessionTokens:
        key = _digest(refresh_token)
        now = int(self._now())
        session = self._sessions()
        try:
            row = session.get(RefreshTokenModel, key)
            if row is None or row.expires_at <= now:
                raise InvalidTokenError("unknown refresh token")
            user_id = row.user_id
            # The one atomic step: only a caller that flips used_at from NULL wins.
            claimed = session.execute(
                update(RefreshTokenModel)
                .where(RefreshTokenModel.token_hash == key, RefreshTokenModel.used_at.is_(None))
                .values(used_at=now)
            ).rowcount
            session.commit()
            if claimed != 1:
                used_at = session.execute(
                    select(RefreshTokenModel.used_at).where(RefreshTokenModel.token_hash == key)
                ).scalar_one_or_none()
                if used_at is None or now - used_at > REUSE_GRACE_S:
                    # A rotated token came back late: someone holds a stolen copy.
                    # End every session for that user.
                    session.execute(
                        delete(RefreshTokenModel).where(RefreshTokenModel.user_id == user_id)
                    )
                    session.commit()
                    # A fixed event name only (OWASP A09): no token, user id or address.
                    logger.warning("refresh_token_reuse")
                    raise InvalidTokenError("refresh token already used")
                # Within the grace window (two requests raced): fall through and
                # hand this caller a fresh pair too.
            account = next(
                (
                    a
                    for a in self._load(self.accounts_file, {"accounts": []})["accounts"]
                    if a["user_id"] == user_id
                ),
                None,
            )
            if account is None:
                raise InvalidTokenError("unknown account")
            return self._issue(session, account)
        finally:
            session.close()

    def verify(self, access_token: str) -> VerifiedIdentity:
        try:
            claims = jwt.decode(
                access_token,
                self._signing_key(),
                algorithms=[_ALGORITHM],  # pinned: never "none", never what the header says
                audience=AUDIENCE,
                issuer=ISSUER,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
                leeway=0,
            )
        except jwt.ExpiredSignatureError:
            raise TokenExpiredError("token expired") from None
        except jwt.PyJWTError:
            raise InvalidTokenError("invalid token") from None
        # jwt checks `exp` against the real clock; honour the injected clock too.
        if claims["exp"] <= int(self._now()):
            raise TokenExpiredError("token expired")
        if not isinstance(claims["sub"], str) or not isinstance(claims.get("email"), str):
            raise InvalidTokenError("invalid token")
        return VerifiedIdentity(user_id=claims["sub"], email=claims["email"], provider=self.name)

    def sign_out(self, refresh_token: str) -> None:
        session = self._sessions()
        try:
            session.execute(
                delete(RefreshTokenModel).where(
                    RefreshTokenModel.token_hash == _digest(refresh_token)
                )
            )
            session.commit()
        finally:
            session.close()


__all__ = ["LocalIdentityProvider", "IdentityError", "ACCESS_TTL_S", "REFRESH_TTL_S"]
