import asyncio

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import Session
from app.errors import Problem
from app.limits import check_limit
from app.models import Rider, User, uid
from app.schemas import Login, Registration
from app.security import hasher, token, verify

router = APIRouter(prefix="/api/auth", tags=["Auth"])


async def seed_admin():
    if settings.admin_email and settings.admin_password:
        email = settings.admin_email.strip().lower()
        digest = await asyncio.to_thread(hasher.hash, settings.admin_password)
        stmt = insert(User).values(email=email, role="admin", password_hash=digest)
        async with Session.begin() as db:
            result = await db.scalar(
                stmt.on_conflict_do_update(
                    index_elements=[User.email],
                    set_={"password_hash": digest},
                    where=User.role == "admin",
                ).returning(User.id)
            )
            if not result:
                raise RuntimeError("Configured admin email is already in use")


def credentials(user):
    jwt = token(user)
    return {"id": user.id, "role": user.role, "token": jwt, "access_token": jwt, "token_type": "bearer"}


@router.post("/register", status_code=201)
async def register(body: Registration):
    values = body.model_dump(exclude={"password", "capacity"})
    digest = await asyncio.to_thread(hasher.hash, body.password)
    async with Session.begin() as db:
        user = await db.scalar(
            insert(User)
            .values(**values, id=uid(), password_hash=digest)
            .on_conflict_do_nothing()
            .returning(User)
        )
        if not user:
            raise Problem(409, "EMAIL_IN_USE")
        if user.role == "rider":
            db.add(Rider(user_id=user.id, capacity=body.capacity))
    return credentials(user)


@router.post("/login")
async def login(body: Login, request: Request):
    await check_limit(f"login:{request.client.host if request.client else 'unknown'}", 10)
    async with Session() as db:
        user = await db.scalar(select(User).where(User.email == body.email))
    if not user or not await verify(user.password_hash, body.password):
        raise Problem(401, "INVALID_CREDENTIALS")
    return credentials(user)
