"""Supabase JWT verification and the current user.

- Tokens are verified against the project's signing keys (JWKS, cached), with
  expiry, audience and (if configured) issuer checks. Asymmetric algorithms only.
- 401: missing, malformed, expired or badly signed token.
- 403: email outside ALLOWED_EMAIL_DOMAIN, no profile, or an inactive profile.
- Roles and departments are loaded from app.user_roles on every request.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import UUID

import jwt
from fastapi import HTTPException, status

ALLOWED_ALGORITHMS = ["ES256", "RS256", "EdDSA"]


class Role(StrEnum):
    FACULTY = "faculty"
    HOD = "hod"
    IQAC = "iqac"
    ADMIN = "admin"  # the VIIT technical owner


@dataclass(frozen=True)
class RoleGrant:
    role: Role
    department_id: UUID | None = None


@dataclass(frozen=True)
class CurrentUser:
    id: UUID
    email: str
    full_name: str = ""
    grants: frozenset[RoleGrant] = field(default_factory=frozenset)

    @property
    def roles(self) -> frozenset[Role]:
        return frozenset(g.role for g in self.grants)

    def has_role(self, role: Role) -> bool:
        return role in self.roles

    def departments_for(self, role: Role) -> frozenset[UUID]:
        return frozenset(
            g.department_id for g in self.grants if g.role == role and g.department_id is not None
        )


def unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def forbidden(detail: str = "Not allowed") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


class TokenVerifier:
    """Verifies Supabase access tokens against a JWKS URL (cached) or a static key set."""

    def __init__(
        self,
        *,
        jwks_url: str = "",
        jwk_set: Mapping[str, Any] | None = None,
        issuer: str = "",
        audience: str = "authenticated",
        leeway_seconds: int = 30,
    ) -> None:
        if not jwks_url and jwk_set is None:
            raise ValueError("TokenVerifier needs a jwks_url or a jwk_set")
        self._client = (
            jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=600) if jwks_url else None
        )
        self._static = jwt.PyJWKSet.from_dict(dict(jwk_set)) if jwk_set is not None else None
        self._issuer = issuer or None
        self._audience = audience
        self._leeway = leeway_seconds

    def _signing_key(self, token: str) -> jwt.PyJWK:
        if self._static is not None:
            kid = jwt.get_unverified_header(token).get("kid")
            for key in self._static.keys:
                if key.key_id == kid:
                    return key
            raise jwt.InvalidTokenError("unknown signing key")
        if self._client is None:  # pragma: no cover - guarded in __init__
            raise jwt.InvalidTokenError("no key source")
        return self._client.get_signing_key_from_jwt(token)

    def verify(self, token: str) -> dict[str, Any]:
        """Return the verified claims or raise jwt.PyJWTError."""
        key = self._signing_key(token)
        claims: dict[str, Any] = jwt.decode(
            token,
            key=key,
            algorithms=ALLOWED_ALGORITHMS,
            audience=self._audience,
            issuer=self._issuer,
            leeway=self._leeway,
            options={"require": ["exp", "sub", "aud"]},
        )
        return claims


def email_allowed(email: str | None, allowed_domain: str) -> bool:
    """True if `email` is in the allowed Google Workspace domain."""
    if not email or not allowed_domain:
        return False
    return email.lower().endswith("@" + allowed_domain.lower().lstrip("@"))


def bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise unauthorized()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise unauthorized("Invalid authorization header")
    return token.strip()
