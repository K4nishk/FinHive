"""The Supabase IdentityProvider: password grant and JWKS verification over httpx.

Supabase's own `role` claim is always "authenticated" and is ignored: the role
comes from the `memberships` table. Selected by settings only.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx
import jwt

from finhive_app.application.interfaces.identity import (
    IdentityError,
    InvalidCredentialsError,
    InvalidTokenError,
    SessionTokens,
    SignInServiceError,
    TokenExpiredError,
    VerifiedIdentity,
)

JWKS_TTL_S = 600  # trust a fetched key set this long
JWKS_MIN_REFETCH_S = 60  # and refetch for an unknown key id at most this often
LEEWAY_S = 30  # clock skew allowed on exp and iat
# The answers that judge the password or the token, when Supabase itself gives them. Any other
# (429, 5xx, a refused public key) says nothing about it, so it is an outage (Q230, rule 12).
_REFUSALS = (400, 403, 422)
_ASYMMETRIC = ["RS256", "ES256"]  # never HS256 (a public key as an HMAC secret) or "none"


def _from_supabase(response: httpx.Response) -> bool:
    """Its errors name a code (`error` in older versions). A proxy or a firewall in between can
    answer 403 too, with a page of its own: that is no verdict on a password."""
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and any(
        isinstance(body.get(k), str) for k in ("error_code", "error")
    )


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
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None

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
            raise SignInServiceError("sign-in service unreachable") from None
        if response.status_code in _REFUSALS and _from_supabase(response):
            if grant == "password":
                raise InvalidCredentialsError("invalid credentials")
            raise InvalidTokenError("refresh refused")
        if response.status_code != 200:
            raise SignInServiceError("unexpected answer")
        try:
            data = response.json()
            return SessionTokens(
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                expires_at=int(data.get("expires_at") or self._now() + int(data["expires_in"])),
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            raise SignInServiceError("malformed sign-in reply") from None

    def sign_in(self, email: str, password: str) -> SessionTokens:
        return self._token_request("password", {"email": email, "password": password})

    def refresh(self, refresh_token: str) -> SessionTokens:
        return self._token_request("refresh_token", {"refresh_token": refresh_token})

    def _fetch_keys(self) -> None:
        try:
            response = self._client.get(f"{self._base}/auth/v1/.well-known/jwks.json")
            response.raise_for_status()
            raw_keys = response.json()["keys"]
            keys: dict[str, jwt.PyJWK] = {}
            for raw in raw_keys:
                try:
                    jwk = jwt.PyJWK(raw)
                except jwt.PyJWTError:
                    continue  # one unusable key does not poison the others
                if jwk.key_id and jwk.algorithm_name in _ASYMMETRIC:
                    keys[jwk.key_id] = jwk
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            raise SignInServiceError("cannot load signing keys") from None
        self._keys = keys
        self._fetched_at = self._now()

    def _signing_key(self, token: str) -> jwt.PyJWK:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.PyJWTError:
            raise InvalidTokenError("invalid token") from None
        now = self._now()
        if self._fetched_at is None or now - self._fetched_at >= JWKS_TTL_S:
            self._fetch_keys()  # first use, or the cache is old: a removed key drops out
        elif kid not in self._keys and now - self._fetched_at >= JWKS_MIN_REFETCH_S:
            self._fetch_keys()  # a rotated key; at most once a minute
        jwk = self._keys.get(kid) if isinstance(kid, str) else None
        if jwk is None:
            raise InvalidTokenError("unknown signing key")
        return jwk

    def verify(self, access_token: str) -> VerifiedIdentity:
        jwk = self._signing_key(access_token)
        try:
            claims = jwt.decode(
                access_token,
                jwk,
                algorithms=[jwk.algorithm_name],  # the key's own algorithm, never the header's
                audience=self._audience,
                issuer=self.issuer,
                options={"require": ["exp", "sub", "aud", "iss"]},
                leeway=LEEWAY_S,
            )
        except jwt.ExpiredSignatureError:
            raise TokenExpiredError("token expired") from None
        except (jwt.PyJWTError, TypeError, ValueError):
            raise InvalidTokenError("invalid token") from None
        if not isinstance(claims["sub"], str) or not isinstance(claims.get("email"), str):
            raise InvalidTokenError("invalid token")
        iat = claims.get("iat")
        return VerifiedIdentity(
            user_id=claims["sub"],
            email=claims["email"],
            provider=self.name,
            issued_at=int(iat) if type(iat) in (int, float) else None,
        )

    def sign_out(self, refresh_token: str) -> None:
        """Supabase ends a session by access token, and this interface holds a refresh
        token. So: refresh, then log out the new session (scope=local) with it.
        Best effort: a refusal or an outage leaves nothing more to do from here."""
        try:
            tokens = self.refresh(refresh_token)
            self._client.post(
                f"{self._base}/auth/v1/logout",
                params={"scope": "local"},
                headers={
                    "apikey": self._anon_key,
                    "Authorization": f"Bearer {tokens.access_token}",
                },
            )
        except (IdentityError, httpx.HTTPError):
            return None
