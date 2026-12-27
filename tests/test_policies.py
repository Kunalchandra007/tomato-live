from conftest import auth
from test_dispatch import many
from test_location import locate

from app.db import Session
from app.models import Offer
from app.modules.dispatch.policies import pressure
from app.modules.dispatch.service import accept, dispatch, waiting
from app.modules.dispatch.sweeper import sweep
from app.redis import redis


async def test_batching(client, actors):
    first, second = actors["riders"][:2]
    a, b, c = await many(actors, 3)
    await locate(client, first, 28.602)
    await accept(first["id"], await dispatch(a))
    await locate(client, second)
    offer = await dispatch(b)
    async with Session() as db:
        assert (await db.get(Offer, offer)).rider_id == first["id"]
    offer = await dispatch(c)
    async with Session() as db:
        assert (await db.get(Offer, offer)).rider_id == second["id"]


async def test_surge(client, actors):
    rider = actors["riders"][0]
    await locate(client, rider, 28.655)
    ids = await many(actors, 4)
    assert not await dispatch(ids[0])
    await sweep()
    assert (await pressure(waiting))["surge"] == 2
    assert await dispatch(ids[0])


async def test_stream_coordinates_are_verified(client, actors):
    from app.modules.dispatch import STREAM
    from test_orders import ready

    rider = actors["riders"][0]
    await locate(client, rider)
    oid = await ready(client, actors)
    _, job = (await redis.xrevrange(STREAM, count=1))[0]
    assert job["order_id"] == oid
    coords = float(job["lat"]), float(job["lng"])
    assert not await dispatch(oid, (coords[0] + 0.001, coords[1]))
    assert await dispatch(oid, coords)
    assert not await dispatch(oid, coords)


async def test_limits(client, actors, monkeypatch):
    import app.modules.riders.location as location

    monkeypatch.setattr(location, "window", lambda *args: "test-ping-limit")
    rider = actors["riders"][0]
    for _ in range(5):
        await locate(client, rider)
    response = await client.post(
        f"/api/riders/{rider['id']}/location", headers=auth(rider), json={"lat": 0, "lng": 0}
    )
    assert response.status_code == 429 and response.json()["error"]["code"] == "RATE_LIMITED"
    assert float(await redis.hget(f"rider:{rider['id']}:pos", "lat")) == 28.6
    import app.limits as limits

    monkeypatch.setattr(limits, "window", lambda scope, seconds: scope)
    for _ in range(10):
        assert (
            await client.post("/api/auth/login", json={"email": "x@y", "password": "a"})
        ).status_code == 401
    assert (
        await client.post("/api/auth/login", json={"email": "x@y", "password": "a"})
    ).status_code == 429


async def test_metrics_report_missing_offers(client, actors):
    from app.modules.auth import seed_admin
    from app.config import settings

    await seed_admin()
    admin = (
        await client.post(
            "/api/auth/login", json={"email": settings.admin_email, "password": settings.admin_password}
        )
    ).json()
    await locate(client, actors["riders"][0])
    one, _ = await many(actors, 2)
    assert await dispatch(one)
    data = (await client.get("/api/admin/metrics?sample=2", headers=auth(admin))).json()[
        "ready_to_offer"
    ]
    assert data["orders"] == 2 and data["offered"] == 1
    assert 0 <= data["p50_seconds"] == data["p95_seconds"]
