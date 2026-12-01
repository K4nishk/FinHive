"""The local IdentityProvider: three accounts, argon2id hashes, self-signed JWTs.

Tokens carry the claims Supabase issues (sub, email, aud, exp, iat, iss), so
`verify` returns the same `VerifiedIdentity` as the Supabase provider. A `role`
claim is written to mirror Supabase ("authenticated") and is never read.

On the owner's own machine these passwords are not a security boundary (D-19).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from loan_manager.application.interfaces.identity import (
    IdentityError,
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
    TokenExpiredError,
    VerifiedIdentity,
)

ISSUER = "local"
AUDIENCE = "authenticated"
ACCESS_TTL_S = 60 * 60
REFRESH_TTL_S = 30 * 24 * 60 * 60
_ALGORITHM = "HS256"
_hasher = PasswordHasher()  # argon2id by default
# Verified against when the email is unknown, so both failures take the same time.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def _write_private(path: Path, data: str) -> None:
    """Write `data` with owner-only permissions, never briefly world-readable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LocalIdentityProvider:
    name = "local"

    def __init__(self, auth_dir: Path, now: Callable[[], float] = time.time) -> None:
        self._dir = Path(auth_dir)
        self._now = now
        self._lock = threading.Lock()

    @property
    def accounts_file(self) -> Path:
        return self._dir / "accounts.json"

    @property
    def _key_file(self) -> Path:
        return self._dir / "signing.key"

    @property
    def _refresh_file(self) -> Path:
        return self._dir / "refresh_tokens.json"

    # --- stores ------------------------------------------------------------
    def _load(self, path: Path, default):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return default

    def _signing_key(self) -> bytes:
        if not self._key_file.exists():
            _write_private(self._key_file, secrets.token_hex(32))
        return bytes.fromhex(self._key_file.read_text().strip())

    # --- accounts (the seed command uses these) ---------------------------------
    def add_account(self, email: str, password: str) -> str:
        """Create an account and return its user id. Refuses a duplicate email."""
        email = email.strip().lower()
        with self._lock:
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

    # --- tokens ---------------------------------------------------------------
    def _issue(self, account: dict) -> SessionTokens:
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
        store = self._load(self._refresh_file, {})
        store = {k: v for k, v in store.items() if v["exp"] > now}  # drop expired
        store[_digest(refresh)] = {
            "user_id": account["user_id"],
            "exp": now + REFRESH_TTL_S,
            "used": False,
        }
        _write_private(self._refresh_file, json.dumps(store))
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
        with self._lock:
            return self._issue(account)

    def refresh(self, refresh_token: str) -> SessionTokens:
        key = _digest(refresh_token)
        with self._lock:
            store = self._load(self._refresh_file, {})
            record = store.get(key)
            if record is None or record["exp"] <= int(self._now()):
                raise InvalidTokenError("unknown refresh token")
            if record["used"]:
                # Reuse of a rotated token: someone holds a stolen copy. End every
                # session for that user.
                store = {k: v for k, v in store.items() if v["user_id"] != record["user_id"]}
                _write_private(self._refresh_file, json.dumps(store))
                raise InvalidTokenError("refresh token already used")
            record["used"] = True
            _write_private(self._refresh_file, json.dumps(store))
            account = next(
                (
                    a
                    for a in self._load(self.accounts_file, {"accounts": []})["accounts"]
                    if a["user_id"] == record["user_id"]
                ),
                None,
            )
            if account is None:
                raise InvalidTokenError("unknown account")
            return self._issue(account)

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
        with self._lock:
            store = self._load(self._refresh_file, {})
            if store.pop(_digest(refresh_token), None) is not None:
                _write_private(self._refresh_file, json.dumps(store))


__all__ = ["LocalIdentityProvider", "IdentityError", "ACCESS_TTL_S", "REFRESH_TTL_S"]
