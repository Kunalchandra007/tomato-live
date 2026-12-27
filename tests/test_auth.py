from app.config import settings
from app.db import Session
from app.models import User
from app.modules.auth import seed_admin


async def test_actors(actors):
    assert set(actors) == {"riders", "restaurants", "customers"}
    async with Session() as db:
        for group, count in [("riders", 5), ("customers", 2), ("restaurants", 2)]:
            assert len(actors[group]) == count
            for actor in actors[group]:
                assert set(actor) == (
                    {"id", "token", "capacity"} if group == "riders" else {"id", "token"}
                )
                user = await db.get(User, actor["id"])
                assert user.role == group[:-1] and user.password_hash is None
                assert (user.lat is None) == (group == "riders")


async def test_auth(client):
    data = {"email": settings.admin_email, "password": settings.admin_password}
    assert (await client.post("/api/auth/register", json={**data, "role": "admin"})).status_code == 422
    await seed_admin()
    assert (await client.post("/api/auth/login", json=data)).json()["role"] == "admin"
    data["email"] = "buyer@example.org"
    assert (await client.post("/api/auth/register", json=data)).status_code == 201
    assert (await client.post("/api/auth/login", json=data)).json()["token"]
    data["password"] = "incorrect"
    assert (await client.post("/api/auth/login", json=data)).status_code == 401
