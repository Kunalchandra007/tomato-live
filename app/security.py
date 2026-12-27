import asyncio
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.config import settings
from app.errors import Problem

hasher = PasswordHasher()
bearer = HTTPBearer(auto_error=False)


class Actor(BaseModel):
    id: str
    role: str


def token(user):
    return jwt.encode(
        {"sub": user.id, "role": user.role, "exp": datetime.now(UTC) + timedelta(hours=24)},
        settings.jwt_secret,
        algorithm="HS256",
    )


async def authenticate(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer)):
    value = creds.credentials if creds else None
    if not value and request.url.path.endswith("/track"):
        value = request.query_params.get("token")
    try:
        claims = jwt.decode(
            value or "",
            settings.jwt_secret,
            algorithms=["HS256"],
            options={"require": ["exp", "sub", "role"]},
        )
        return Actor(id=str(UUID(claims["sub"])), role=claims["role"])
    except (jwt.PyJWTError, ValueError, TypeError):
        raise Problem(401, "UNAUTHORIZED")


Current = Annotated[Actor, Depends(authenticate)]


def require(user, *roles):
    if user.role not in roles:
        raise Problem(403, "FORBIDDEN")


def rider_only(user, rider_id):
    require(user, "rider")
    if str(rider_id) != user.id:
        raise Problem(403, "FORBIDDEN")


async def verify(digest, password):
    try:
        return bool(digest) and await asyncio.to_thread(hasher.verify, digest, password)
    except (VerificationError, InvalidHashError):
        return False
