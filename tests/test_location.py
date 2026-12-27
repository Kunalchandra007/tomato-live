import time

from conftest import auth

from app.modules.riders.location import nearby, remove_stale
from app.redis import redis


async def locate(client, rider, lat=28.6, lng=77.2):
    result = await client.post(
        f"/api/riders/{rider['id']}/location", headers=auth(rider), json={"lat": lat, "lng": lng}
    )
    assert result.status_code == 200 and result.json() == {"ok": True}


async def test_offline(client, actors):
    rider = actors["riders"][0]
    assert not await nearby(28.6, 77.2, 5000)
    await locate(client, rider)
    assert (await nearby(28.6, 77.2, 5000))[0][0] == rider["id"]
    await redis.zadd("riders:seen", {rider["id"]: time.time() - 61})
    assert not await nearby(28.6, 77.2, 5000)
    await remove_stale()
    assert await redis.zcard("riders:geo") == 0
    await locate(client, rider)
    assert await nearby(28.6, 77.2, 5000)
    path = f"/api/riders/{rider['id']}/location"
    assert (await client.post(path, headers=auth(rider), json={"lat": 91, "lng": 1})).status_code == 422
    assert (
        await client.post(path, headers=auth(actors["riders"][1]), json={"lat": 1, "lng": 1})
    ).status_code == 403
