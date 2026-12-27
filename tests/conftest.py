import os
import subprocess
import sys
from uuid import uuid4

import asyncpg
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.config import settings

source = make_url(settings.database_url)
test_db = "test_" + uuid4().hex
settings.database_url = source.set(database=test_db).render_as_string(hide_password=False)
settings.redis_url = (
    make_url(settings.redis_url).set(database="15").render_as_string(hide_password=False)
)
settings.enable_eval_endpoints = True
settings.run_worker = False
settings.gemini_api_key = None
settings.admin_email = "admin@example.org"
settings.admin_password = "integration-test"

# Construct clients only after configuring the isolated database and Redis index.
from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.redis import redis  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
async def services():
    conn = await asyncpg.connect(
        source.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    await conn.execute(f"CREATE DATABASE {test_db}")
    try:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=True,
            env={**os.environ, "DATABASE_URL": settings.database_url},
        )
        if await redis.dbsize():
            pytest.fail("Redis database 15 must be empty and dedicated to tests")
        async with app.router.lifespan_context(app):
            yield
    finally:
        await engine.dispose()
        await conn.execute(f"DROP DATABASE {test_db}")
        await conn.close()


@pytest.fixture(autouse=True)
async def clean(services):
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE users CASCADE"))
    try:
        yield
    finally:
        await redis.flushdb()


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def auth(actor):
    return {"Authorization": "Bearer " + actor["token"]}


@pytest.fixture
async def actors(client):
    response = await client.post(
        "/api/eval/actors",
        json={"riders": 5, "customers": 2, "restaurants": 2, "near": {"lat": 28.6, "lng": 77.2}},
    )
    assert response.status_code == 200
    return response.json()
