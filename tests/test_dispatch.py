import asyncio
import os
import time

import pytest
from conftest import auth
from sqlalchemy import func, update
from test_location import locate
from test_orders import ready

from app.config import settings
from app.db import Session
from app.errors import Problem
from app.models import Offer, Order, Rider, uid
from app.modules.admin import invariants
from app.modules.dispatch.service import accept, dispatch, expire
from app.modules.dispatch.sweeper import sweep
from app.modules.orders.state_machine import transition
from app.redis import redis
from app.security import Actor

pytestmark = pytest.mark.parametrize("repeat", range(int(os.getenv("RACE_RUNS", 1))), indirect=True)


@pytest.fixture(autouse=True)
def repeat(request):
    return request.param


async def many(actors, count):
    ids = [uid() for _ in range(count)]
    async with Session.begin() as db:
        db.add_all(
            [
                Order(
                    id=oid,
                    restaurant_id=actors["restaurants"][0]["id"],
                    customer_id=actors["customers"][0]["id"],
                    status="READY",
                    payment_status="PAID",
                    ready_at=func.now(),
                    pickup_lat=28.6,
                    pickup_lng=77.2,
                    drop_lat=28.61,
                    drop_lng=77.2,
                    items=[],
                    total=100,
                )
                for oid in ids
            ]
        )
    return ids


async def test_parallel(client, actors):
    oid = await ready(client, actors)
    rider = actors["riders"][0]
    await locate(client, rider)
    await redis.zadd("riders:seen", {rider["id"]: time.time() - 61})
    assert await dispatch(oid) is None
    await locate(client, rider)
    offers = await asyncio.gather(*(dispatch(oid) for _ in range(20)))
    assert sum(bool(i) for i in offers) == 1
    offer_id = next(i for i in offers if i)
    url = f"/api/riders/{rider['id']}/offers"
    assert (await client.get(url, headers=auth(rider))).json() == {
        "offers": [{"offer_id": offer_id, "order_id": oid}]
    }
    results = await asyncio.gather(
        *(client.post(f"{url}/{offer_id}/accept", headers=auth(rider)) for _ in range(20))
    )
    assert all(r.status_code == 200 for r in results)
    async with Session() as db:
        assert (await db.get(Order, oid)).rider_id == rider["id"]
        assert (await db.get(Rider, rider["id"])).load == 1
    assert (await invariants())["ok"]


async def test_capacity(client, actors):
    for i, rider in enumerate(actors["riders"]):
        await locate(client, rider, 28.6 + i / 1000)
    offers = await asyncio.gather(*(dispatch(oid) for oid in await many(actors, 50)))
    assert sum(bool(i) for i in offers) == 10
    assert (await invariants())["ok"]


async def test_expiry(client, actors, monkeypatch):
    one, two = actors["riders"][:2]
    await locate(client, one)
    await locate(client, two, 28.61)
    (oid,) = await many(actors, 1)
    monkeypatch.setattr(settings, "offer_ttl_seconds", 0.04)
    first = await dispatch(oid)
    await asyncio.sleep(0.06)
    path = f"/api/riders/{one['id']}/offers/{first}/accept"
    result = await client.post(path, headers=auth(one))
    assert result.status_code == 409 and result.json()["error"]["code"] == "OFFER_EXPIRED"
    monkeypatch.setattr(settings, "offer_ttl_seconds", 30)
    await sweep()
    second = await dispatch(oid)
    assert (await client.post(path, headers=auth(one))).json()["error"]["code"] == "OFFER_EXPIRED"
    assert (await accept(two["id"], second)).rider_id == two["id"]
    assert (await invariants())["ok"]


async def test_races(client, actors):
    rider = actors["riders"][0]
    rid = rider["id"]
    await locate(client, rider)
    actor = Actor(role="restaurant", id=actors["restaurants"][0]["id"])
    async with Session.begin() as db:
        (await db.get(Rider, rid)).capacity = 100

    async def race(oid, cancel, past):
        offer_id = await dispatch(oid)
        assert offer_id
        if past:
            async with Session.begin() as db:
                await db.execute(update(Offer).where(Offer.id == offer_id).values(expires_at=func.now()))

        async def contend():
            if cancel:
                async with Session.begin() as db:
                    await transition(db, oid, "CANCELLED", actor)
            else:
                assert await expire(oid, offer_id) == past

        async def attempt():
            try:
                await accept(rid, offer_id)
                assert not past
            except Problem as exc:
                assert exc.status == 409
                assert exc.code == ("OFFER_UNAVAILABLE" if cancel else "OFFER_EXPIRED")
                assert cancel or past

        await asyncio.gather(contend(), attempt())

    ids = await many(actors, 100)
    for start in range(0, 100, 10):
        await asyncio.gather(
            *(race(ids[i], i >= 50, i < 50 and i % 2 == 0) for i in range(start, start + 10))
        )
        assert (await invariants())["ok"]
