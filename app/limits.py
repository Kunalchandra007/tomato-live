import time

from app.errors import Problem
from app.redis import redis


def window(scope, seconds):
    return f"limit:{scope}:{int(time.time()) // seconds}"


async def check_limit(scope, maximum, seconds=60):
    key = window(scope, seconds)
    async with redis.pipeline() as pipe:
        pipe.incr(key)
        pipe.expire(key, seconds + 1, nx=True)
        count, _ = await pipe.execute()
    if count > maximum:
        raise Problem(429, "RATE_LIMITED")
