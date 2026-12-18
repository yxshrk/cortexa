"""FastAPI dependencies: the signed-in user and the shared Supabase client."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Depends, Header, HTTPException
from supabase import Client, create_client
from supabase_auth.errors import AuthError, AuthRetryableError

from settings import get_settings

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class User:
    id: str


@lru_cache(maxsize=1)
def get_supabase() -> Client:
    """Service-role Supabase client. Bypasses RLS, so every route that takes a
    project (or anything in one) must go through services.access first."""
    settings = get_settings()
    return create_client(
        settings.supabase_url,
        settings.supabase_service_role_key,
    )


def get_current_user(
    authorization: str | None = Header(default=None),
    sb: Client = Depends(get_supabase),
) -> User:
    """Verify the caller's Supabase access token.

    ``get_claims`` checks the signature locally against the project's public
    keys, and falls back to asking Supabase Auth for projects still on the
    legacy shared secret. A plain ``def`` so FastAPI runs it off the event loop.
    """
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(401, "sign in required")
    try:
        result = sb.auth.get_claims(token.strip())
    except AuthRetryableError as e:
        log.warning("Supabase Auth unreachable: %s", e)
        raise HTTPException(503, "sign-in service unavailable, try again") from e
    except (AuthError, jwt.PyJWTError, ValueError) as e:
        raise HTTPException(401, "session is invalid or expired") from e
    claims = result["claims"] if result else {}
    # API keys are JWTs from the same issuer; only user sessions have this role.
    if claims.get("role") != "authenticated" or not claims.get("sub"):
        raise HTTPException(401, "session is invalid or expired")
    return User(id=claims["sub"])
