import logging
from redis.exceptions import RedisError
from app.redis import redis

STREAM = "dispatch:jobs"


async def enqueue(order_id, *, retry=False):
    try:
        if retry and not await redis.set(f"dispatch:retry:{order_id}", "1", nx=True, ex=2):
            return
        await redis.xadd(STREAM, {"order_id": order_id}, maxlen=100000)
    except RedisError:
        logging.warning("Queue unavailable, sweeper will retry %s", order_id)
