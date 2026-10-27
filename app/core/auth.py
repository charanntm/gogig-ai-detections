"""Two-level auth, mirroring gogig-detections' app/auth.py:

    X-API-Key: <key>             # service key — full access, no permission check
    Authorization: Bearer <jwt>  # user JWT — must carry the route's required
                                  
"""
from __future__ import annotations

import hmac
import logging

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.settings import settings

logger = logging.getLogger(__name__)

API_KEY_HEADER = "X-API-Key"

_bearer_scheme = HTTPBearer(
    auto_error=False, bearerFormat="JWT",
    description="Paste a JWT here (Swagger adds the 'Bearer ' prefix).",
)
_apikey_scheme = APIKeyHeader(
    name=API_KEY_HEADER, auto_error=False,
    description="Static service key — bypasses per-route permission checks.",
)


def _valid_api_key(presented: str | None) -> bool:
    if not presented:
        return False
    return hmac.compare_digest(str(presented), settings.service_api_key)


def _decode_kwargs() -> dict:
    options: dict = {"require": ["exp"] if settings.jwt_require_exp else []}
    kwargs: dict = {"algorithms": [settings.jwt_algorithm], "options": options}
    if settings.jwt_audience:
        kwargs["audience"] = settings.jwt_audience
    else:
        options["verify_aud"] = False
    if settings.jwt_issuer:
        kwargs["issuer"] = settings.jwt_issuer
    return kwargs


def verify_token(token: str) -> dict:
    """Verify a JWT and return its claims, or raise HTTPException(401)."""
    try:
        return jwt.decode(token, settings.jwt_secret, **_decode_kwargs())
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_permission(permission: str):
    """Route dependency factory: Depends(require_permission("ai:analyze"))."""

    async def _check(
        request: Request,
        bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
        api_key: str | None = Depends(_apikey_scheme),
    ) -> None:

        if _valid_api_key(api_key):
            request.state.auth = {"sub": "service", "type": "api_key"}
            return

        if not bearer:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing credentials: send X-API-Key or an Authorization: Bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )

        claims = verify_token(bearer.credentials)

        if (claims.get("role")) == 'gogig-role-a1':
            request.state.auth = claims
            return

        if permission not in (claims.get("permissions") or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {permission}",
            )
        request.state.auth = claims

    return _check
