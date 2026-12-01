"""The Supabase IdentityProvider: password grant and JWKS verification over httpx.

Supabase's own `role` claim is always "authenticated" and is ignored: the role
comes from the `memberships` table. Selected by settings only.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx
import jwt

from loan_manager.application.interfaces.identity import (
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
    TokenExpiredError,
    VerifiedIdentity,
)

_ASYMMETRIC = ["RS256", "ES256"]  # never HS256 (a public key as an HMAC secret) or "none"


class SupabaseIdentityProvider:
    name = "supabase"

    def __init__(
        self,
        url: str,
        anon_key: str,
        audience: str = "authenticated",
        client: httpx.Client | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._base = url.rstrip("/")
        self._anon_key = anon_key
        self._audience = audience
        self._client = client or httpx.Client(timeout=10.0)
        self._now = now
        self._jwks: jwt.PyJWKSet | None = None

    @property
    def issuer(self) -> str:
        return f"{self._base}/auth/v1"

    def _token_request(self, grant: str, body: dict) -> SessionTokens:
        try:
            response = self._client.post(
                f"{self._base}/auth/v1/token",
                params={"grant_type": grant},
                json=body,
                headers={"apikey": self._anon_key},
            )
        except httpx.HTTPError:
            raise InvalidCredentialsError("sign-in service unreachable") from None
        if response.status_code != 200:
            if grant == "password":
                raise InvalidCredentialsError("invalid credentials")
            raise InvalidTokenError("refresh refused")
        data = response.json()
        try:
            return SessionTokens(
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                expires_at=int(data.get("expires_at") or self._now() + int(data["expires_in"])),
            )
        except (KeyError, TypeError, ValueError):
            raise InvalidTokenError("malformed sign-in reply") from None

    def sign_in(self, email: str, password: str) -> SessionTokens:
        return self._token_request("password", {"email": email, "password": password})

    def refresh(self, refresh_token: str) -> SessionTokens:
        return self._token_request("refresh_token", {"refresh_token": refresh_token})

    def _fetch_jwks(self) -> jwt.PyJWKSet:
        try:
            response = self._client.get(f"{self._base}/auth/v1/.well-known/jwks.json")
            response.raise_for_status()
            return jwt.PyJWKSet.from_dict(response.json())
        except (httpx.HTTPError, ValueError, jwt.PyJWTError):
            raise InvalidTokenError("cannot load signing keys") from None

    def _signing_key(self, token: str):
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise InvalidTokenError("invalid token") from None
        kid = header.get("kid")
        for attempt in (0, 1):  # a second pass re-fetches once, for a rotated key
            if self._jwks is None or attempt == 1:
                self._jwks = self._fetch_jwks()
            for key in self._jwks.keys:
                if key.key_id == kid:
                    return key.key
        raise InvalidTokenError("unknown signing key")

    def verify(self, access_token: str) -> VerifiedIdentity:
        key = self._signing_key(access_token)
        try:
            claims = jwt.decode(
                access_token,
                key,
                algorithms=_ASYMMETRIC,
                audience=self._audience,
                issuer=self.issuer,
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.ExpiredSignatureError:
            raise TokenExpiredError("token expired") from None
        except jwt.PyJWTError:
            raise InvalidTokenError("invalid token") from None
        if not isinstance(claims["sub"], str) or not isinstance(claims.get("email"), str):
            raise InvalidTokenError("invalid token")
        return VerifiedIdentity(user_id=claims["sub"], email=claims["email"], provider=self.name)

    def sign_out(self, refresh_token: str) -> None:
        # Supabase revokes a session by access token, which this interface does not
        # carry. The desktop drops its tokens; the access token lapses on its own.
        return None
