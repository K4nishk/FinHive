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

from finhive_app.application.interfaces.identity import (
    IdentityError,
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
    TokenExpiredError,
    VerifiedIdentity,
)
from finhive_app.infrastructure.auth.models import RefreshTokenModel
from finhive_app.infrastructure.logging.logger import get_logger
from finhive_app.infrastructure.security import windows_acl

logger = get_logger(__name__)

ISSUER = "local"
AUDIENCE = "authenticated"
ACCESS_TTL_S = 60 * 60
REFRESH_TTL_S = 30 * 24 * 60 * 60
REUSE_GRACE_S = 10  # a reuse this soon after rotation gets a fresh pair, as Supabase does
MIN_PASSWORD_LENGTH = 12
PENDING_TTL_S = 24 * 60 * 60  # Q152: a pending password not confirmed in a day is dropped
SESSION_CLAIM = "sep"  # the account's session number when the token was issued (W-ACCT)
_ALGORITHM = "HS256"
_hasher = PasswordHasher()  # argon2id by default
# Verified against when the email is unknown, so both failures take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))
# One per process, not per provider object (two first requests may each build a provider): every
# read-change-write of the accounts file holds it, so two adds at once lose no account (Q160).
_ACCOUNTS_LOCK = threading.Lock()


_SALT_MARK = "salt:"  # `signing.key` holds a salt, not a key (Q241)


class AccountExistsError(ValueError):
    """An account with that email is there already."""


class _SessionsEndedError(InvalidTokenError):
    """The account's sessions were ended while new tokens were being made."""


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


def _matches(password_hash: str, password: str) -> bool:
    try:
        _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False
    return True


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LocalIdentityProvider:
    name = "local"

    def __init__(
        self,
        auth_dir: Path,
        session_factory: Callable[[], Session],
        now: Callable[[], float] = time.time,
        derive_key: Callable[[bytes], bytes] | None = None,
    ) -> None:
        """`session_factory` opens a session on the ledger (the `refresh_tokens`
        table, from Alembic revision 0002). `derive_key` turns the salt in `signing.key` into the
        sign-in key with the master key (Q241): the file alone then signs nothing. Without it
        (tools and tests that have no master key) the file holds the key itself, as before."""
        self._derive_key = derive_key
        self._dir = Path(auth_dir)
        self._sessions = session_factory
        self._now = now
        self._lock = _ACCOUNTS_LOCK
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
                                handle.write(self._new_key_text())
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
                    key = self._read_key()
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

    def _new_key_text(self) -> str:
        fresh = secrets.token_hex(32)
        return fresh if self._derive_key is None else _SALT_MARK + fresh

    def _key_from(self, text: str) -> bytes:
        if text.startswith(_SALT_MARK):
            if self._derive_key is None:
                raise ValueError("a salt, and no master key to use it with")
            salt = bytes.fromhex(text.removeprefix(_SALT_MARK))
            if len(salt) < 32:
                raise ValueError("the salt is too short")
            return self._derive_key(salt)
        return bytes.fromhex(text)

    def _read_key(self) -> bytes:
        text = self._key_file.read_text(encoding="utf-8").strip()
        if self._derive_key is not None and not text.startswith(_SALT_MARK):
            # A key from before Q241, in plain text: a copy of the folder may hold it, so it is
            # replaced and not wrapped. A page that is open renews its session with its cookie.
            logger.warning("the sign-in key was in plain text: replaced")
            return self._replace_key()
        return self._key_from(text)

    def _replace_key(self) -> bytes:
        """A new `signing.key` in one step. The caller holds the lock."""
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix="signing.key.")
        try:
            text = self._new_key_text()
            with os.fdopen(fd, "w") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            windows_acl.restrict_to_current_user(Path(tmp), directory=False)
            os.replace(tmp, self._key_file)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return self._key_from(text)

    # --- accounts (the seed command uses these) ---------------------------------
    def has_accounts(self) -> bool:
        return bool(self._load(self.accounts_file, {"accounts": []})["accounts"])

    def add_account(
        self,
        email: str,
        password: str,
        *,
        before_saving: Callable[[str], None] | None = None,
        temporary: bool = False,
    ) -> str:
        """Create an account and return its user id. Refuses a duplicate email, an
        empty password and a short one. `before_saving` gets the new user id first: if it
        raises, no account is written. `temporary`: someone else saw the password, so its owner
        must choose a new one before anything else (Q226)."""
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
        email = email.strip().lower()
        with self._lock:
            self._ensure_dir()
            accounts = self._load(self.accounts_file, {"accounts": []})
            if any(a["email"] == email for a in accounts["accounts"]):
                raise AccountExistsError("account already exists")
            user_id = str(uuid.uuid4())
            if before_saving is not None:
                before_saving(user_id)
            account = {
                "user_id": user_id,
                "email": email,
                "password_hash": _hasher.hash(password),
            }
            if temporary:
                account["temporary"] = True
            accounts["accounts"].append(account)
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

    # --- password changes (lane W-ACCT: Q134 to Q138, Q150, Q152, Q153) ------------------------
    #
    # An account may carry `pending`: {password_hash, expires_at, saved} (only the argon2 hash of
    # the new password, Q137) and `session`: a number every token carries as `sep`. Raising it
    # ends every session of that user at once: access tokens stop verifying and the refresh
    # tokens are deleted. Single instance (Q160) means this process is the only writer.

    def _accounts(self) -> dict:
        return self._load(self.accounts_file, {"accounts": []})

    @staticmethod
    def _by_id(accounts: dict, user_id: str) -> dict | None:
        return next((a for a in accounts["accounts"] if a["user_id"] == user_id), None)

    def _live_pending(self, account: dict) -> dict | None:
        pending = account.get("pending")
        if pending is None or pending["expires_at"] <= int(self._now()):
            return None
        return pending

    def _drop_expired(self, accounts: dict, account: dict) -> None:
        if account.get("pending") is not None and self._live_pending(account) is None:
            del account["pending"]  # Q152: unconfirmed for 24 hours, the old password stays
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))

    def rotate_signing_key(self) -> None:
        """Lane W-ACCT (Q141): a new sign-in key, used at once; every web session ends.

        The new key goes to a restricted temporary file that replaces `signing.key` in one step
        (`os.replace`), so a crash leaves the old key or the new one. Tokens signed with the old
        key stop verifying, and every refresh token is deleted."""
        with self._lock:
            self._ensure_dir()
            self._key = self._replace_key()
        session = self._sessions()
        try:
            session.execute(delete(RefreshTokenModel))
            session.commit()
        finally:
            session.close()
        logger.warning("sign-in key rotated: every web session ended")

    def _end_sessions(self, user_id: str) -> None:
        session = self._sessions()
        try:
            session.execute(delete(RefreshTokenModel).where(RefreshTokenModel.user_id == user_id))
            session.commit()
        finally:
            session.close()

    def email_of(self, user_id: str) -> str | None:
        account = self._by_id(self._accounts(), user_id)
        return account["email"] if account else None

    def user_number(self, user_id: str) -> int | None:
        """The account's place in the accounts file, from 1: what audit lines name (Q150), never
        the user id or the email."""
        for number, account in enumerate(self._accounts()["accounts"], start=1):
            if account["user_id"] == user_id:
                return number
        return None

    def start_password_change(self, user_id: str, current_password: str, new_password: str) -> int:
        """Q136: store `new_password` as PENDING (its argon2 hash only) once `current_password`
        is right. The current password keeps working. Returns when the pending one expires (Unix
        seconds). Raises InvalidCredentialsError for a wrong current password, ValueError for a
        short new one, LookupError for an unknown user."""
        if len(new_password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
        account = self._by_id(self._accounts(), user_id)
        if account is None:
            raise LookupError("no such account")
        if not _matches(account["password_hash"], current_password):
            raise InvalidCredentialsError("invalid credentials")
        new_hash = _hasher.hash(new_password)
        expires_at = int(self._now()) + PENDING_TTL_S
        with self._lock:
            accounts = self._accounts()
            account = self._by_id(accounts, user_id)
            if account is None:  # pragma: no cover - accounts are never deleted
                raise LookupError("no such account")
            account["pending"] = {
                "password_hash": new_hash,
                "expires_at": expires_at,
                "saved": False,
            }
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))
        return expires_at

    def check_password(self, user_id: str, password: str) -> bool:
        """True when `password` is the user's current password (argon2 `verify`). The step-up
        check before the owner's key backup and team reset (Q182). Never logs either value."""
        account = self._by_id(self._accounts(), user_id)
        return account is not None and _matches(account["password_hash"], password)

    def confirm_pending_saved(self, user_id: str) -> bool:
        """The user says they saved the pending password: its first sign-in may now make it
        current. False when nothing is pending (or it expired, which drops it)."""
        with self._lock:
            accounts = self._accounts()
            account = self._by_id(accounts, user_id)
            if account is None:
                return False
            self._drop_expired(accounts, account)
            pending = self._live_pending(account)
            if pending is None:
                return False
            pending["saved"] = True
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))
            return True

    def pending_expires_at(self, user_id: str) -> int | None:
        with self._lock:
            accounts = self._accounts()
            account = self._by_id(accounts, user_id)
            if account is None:
                return None
            self._drop_expired(accounts, account)
            pending = self._live_pending(account)
            return pending["expires_at"] if pending else None

    def must_change_password(self, user_id: str) -> bool:
        """True while the account still has a password that someone else gave it (Q226)."""
        account = self._by_id(self._accounts(), user_id)
        return account is not None and account.get("temporary") is True

    def set_switched_off(self, user_id: str, off: bool) -> None:
        """Q226: a switched-off account cannot sign in (the same answer as a wrong password).
        Both ways end every session and drop a pending password, so nothing issued or started
        before the switch works after it."""
        with self._lock:
            accounts = self._accounts()
            account = self._by_id(accounts, user_id)
            if account is None:
                raise LookupError("no such account")
            if off:
                account["off"] = True
            else:
                account.pop("off", None)
            account.pop("pending", None)
            account["session"] = int(account.get("session", 0)) + 1
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))
        self._end_sessions(user_id)

    def reset_password(self, user_id: str, new_password: str) -> None:
        """Q153: the owner's reset is immediate. The old password stops, any pending one is
        dropped and every session of that user ends. The caller checks who may be reset."""
        if len(new_password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
        new_hash = _hasher.hash(new_password)
        with self._lock:
            accounts = self._accounts()
            account = self._by_id(accounts, user_id)
            if account is None:
                raise LookupError("no such account")
            account["password_hash"] = new_hash
            account["temporary"] = True  # the owner saw it: the member must choose their own
            account.pop("pending", None)
            account["session"] = int(account.get("session", 0)) + 1
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))
        self._end_sessions(user_id)
        logger.warning("password reset for user %d by owner", self.user_number(user_id) or 0)

    def _promote_pending(self, user_id: str, pending_hash: str) -> dict:
        """Q136 completed: the saved pending password signed in. It becomes current, and every
        other session of the user ends (Q152). Returns the updated account."""
        with self._lock:
            accounts = self._accounts()
            account = self._by_id(accounts, user_id)
            pending = self._live_pending(account) if account else None
            if (
                account is None
                or account.get("off")
                or pending is None
                or pending["password_hash"] != pending_hash
            ):
                raise InvalidCredentialsError("invalid credentials")  # changed under us
            account["password_hash"] = pending_hash
            account.pop("temporary", None)
            del account["pending"]
            account["session"] = int(account.get("session", 0)) + 1
            _write_private(self.accounts_file, json.dumps(accounts, indent=2))
        self._end_sessions(user_id)
        logger.warning("password changed by user %d", self.user_number(user_id) or 0)
        return account

    # --- tokens ---------------------------------------------------------------
    def _issue(self, session: Session, account: dict) -> SessionTokens:
        """Raises _SessionsEndedError when the account's sessions were ended (a reset, switched
        off, a key rotation) after `account` was read: that deleted the refresh tokens there were,
        so one stored later would outlive it."""
        now = int(self._now())
        expires_at = now + ACCESS_TTL_S
        key = self._signing_key()
        access = jwt.encode(
            {
                "sub": account["user_id"],
                "email": account["email"],
                "aud": AUDIENCE,
                "iss": ISSUER,
                "iat": now,
                "exp": expires_at,
                "role": "authenticated",
                SESSION_CLAIM: int(account.get("session", 0)),
            },
            key,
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
        # Stored first, then checked: whoever ends the sessions changes the file, then deletes.
        current = self._by_id(self._accounts(), account["user_id"])
        if (
            current is None
            or current.get("off")
            or int(current.get("session", 0)) != int(account.get("session", 0))
            or self._signing_key() != key
        ):
            session.execute(
                delete(RefreshTokenModel).where(RefreshTokenModel.token_hash == _digest(refresh))
            )
            session.commit()
            raise _SessionsEndedError("signed out since")
        return SessionTokens(access_token=access, refresh_token=refresh, expires_at=expires_at)

    # --- IdentityProvider ------------------------------------------------------
    def sign_in(self, email: str, password: str) -> SessionTokens:
        """The current password signs in. If it does not match, the account's pending password
        (Q136), once the user confirmed they saved it, is tried: a match makes it current. A
        failure always costs two argon2 checks (the second against a dummy hash when nothing is
        pending, or for an unknown email), so the time taken says neither."""
        account = self._find(email)
        if account is not None and account.get("off"):
            account = None  # switched off: the same work and the same answer as an unknown email
        if not _matches(account["password_hash"] if account else _DUMMY_HASH, password):
            pending = self._live_pending(account) if account else None
            usable = pending is not None and pending.get("saved") is True
            candidate = pending["password_hash"] if usable else _DUMMY_HASH
            if not (_matches(candidate, password) and usable and account is not None):
                raise InvalidCredentialsError("invalid credentials")
            account = self._promote_pending(account["user_id"], candidate)
        if account is None:  # pragma: no cover - only if the dummy hash matched
            raise InvalidCredentialsError("invalid credentials")
        session = self._sessions()
        try:
            return self._issue(session, account)
        except _SessionsEndedError:  # the password that was checked is not the password any more
            raise InvalidCredentialsError("invalid credentials") from None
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
            if account is None or account.get("off"):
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
        # A password change or reset (and a key rotation) raises the account's session number:
        # a token issued before it no longer verifies. A token with no number (issued by the build
        # before W-ACCT) counts as session 0.
        account = self._by_id(self._accounts(), claims["sub"])
        if (
            account is None
            or account.get("off")
            or claims.get(SESSION_CLAIM, 0) != int(account.get("session", 0))
        ):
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
