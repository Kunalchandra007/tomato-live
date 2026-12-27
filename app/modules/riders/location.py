import time
from datetime import UTC, datetime

from app.config import settings
from app.errors import Problem
from app.limits import window
from app.redis import redis

# The fixed route leg is cached on assignment and status changes. Compute only the
# moving leg here and fan out on the Redis server within the same ping pipeline.
FANOUT = r"""
local count = redis.call("INCR", KEYS[2])
if count == 1 then redis.call("EXPIRE", KEYS[2], 2) end
if count > 5 then return 0 end
redis.call("GEOADD", "riders:geo", ARGV[2], ARGV[4], ARGV[5])
redis.call("ZADD", "riders:seen", ARGV[6], ARGV[5])
redis.call("HSET", KEYS[3], "lat", ARGV[1], "lng", ARGV[2], "at", ARGV[6])
local lat, lng = tonumber(ARGV[1]), tonumber(ARGV[2])
for _, id in ipairs(redis.call('SMEMBERS', KEYS[1])) do
    local route = redis.call('HMGET', 'order:'..id..':route', 'lat','lng','remaining','status')
    if route[1] then
        local a, b = math.rad(lat), math.rad(tonumber(route[1]))
        local h = math.sin((a-b)/2)^2 + math.cos(a)*math.cos(b)*math.sin(math.rad(lng-tonumber(route[2]))/2)^2
        local leg = 12742000 * math.asin(math.sqrt(math.min(1,h))) * 1.3 / 6
        local data = cjson.encode({order_id=id, status=route[4], rider={lat=lat,lng=lng},
                                   at=ARGV[3], eta_seconds=math.floor(leg+tonumber(route[3])+0.5)})
        redis.call('PUBLISH', 'order:'..id, 'event: location\ndata: '..data..'\n\n')
    end
end
return 1
"""


def geo_lat(lat):
    # Redis GEO uses Web Mercator. Preserve the full latitude in the position hash.
    return min(85.051128, max(-85.051128, lat))


async def ping(rider_id, point):
    now = time.time()
    async with redis.pipeline(transaction=False) as pipe:
        pipe.eval(
            FANOUT,
            3,
            f"rider:{rider_id}:orders",
            window(f"ping:{rider_id}", 1),
            f"rider:{rider_id}:pos",
            point.lat,
            point.lng,
            datetime.now(UTC).isoformat(),
            geo_lat(point.lat),
            rider_id,
            now,
        )
        (allowed,) = await pipe.execute()
        if not allowed:
            raise Problem(429, "RATE_LIMITED")


async def nearby(lat, lng, radius):
    hits = await redis.geosearch(
        "riders:geo",
        longitude=lng,
        latitude=geo_lat(lat),
        radius=radius,
        unit="m",
        sort="ASC",
        count=100,
        withdist=True,
    )
    if not hits:
        return []
    scores = await redis.zmscore("riders:seen", [rid for rid, _ in hits])
    cutoff = time.time() - settings.rider_offline_seconds
    return [(rid, distance) for (rid, distance), seen in zip(hits, scores) if seen and seen >= cutoff]


async def remove_stale():
    # Atomic check/removal so an incoming ping cannot be deleted by a stale sweep.
    await redis.eval(
        """
        local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 1000)
        for _, id in ipairs(ids) do
            redis.call('ZREM', KEYS[1], id)
            redis.call('ZREM', KEYS[2], id)
        end
        return #ids
    """,
        2,
        "riders:seen",
        "riders:geo",
        time.time() - settings.rider_offline_seconds,
    )
