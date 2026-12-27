import time

from app.config import settings
from app.redis import redis


def geo_lat(lat):
    # Redis GEO uses Web Mercator. Preserve the full latitude in the position hash.
    return min(85.051128, max(-85.051128, lat))


async def ping(rider_id, point):
    now = time.time()
    async with redis.pipeline(transaction=False) as pipe:
        pipe.geoadd("riders:geo", [point.lng, geo_lat(point.lat), rider_id])
        pipe.zadd("riders:seen", {rider_id: now})
        pipe.hset(f"rider:{rider_id}:pos", mapping={"lat": point.lat, "lng": point.lng, "at": now})
        await pipe.execute()


async def nearby(lat, lng, radius):
    hits = await redis.geosearch("riders:geo", longitude=lng, latitude=geo_lat(lat), radius=radius,
                                 unit="m", sort="ASC", count=100, withdist=True)
    if not hits:
        return []
    scores = await redis.zmscore("riders:seen", [rid for rid, _ in hits])
    cutoff = time.time() - settings.rider_offline_seconds
    return [(rid, distance) for (rid, distance), seen in zip(hits, scores) if seen and seen >= cutoff]


async def remove_stale():
    # Atomic check/removal so an incoming ping cannot be deleted by a stale sweep.
    await redis.eval("""
        local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 1000)
        for _, id in ipairs(ids) do
            redis.call('ZREM', KEYS[1], id)
            redis.call('ZREM', KEYS[2], id)
        end
        return #ids
    """, 2, "riders:seen", "riders:geo", time.time() - settings.rider_offline_seconds)
