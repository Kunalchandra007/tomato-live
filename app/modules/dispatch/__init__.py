import logging

from redis.exceptions import RedisError

from app.redis import redis

STREAM = "dispatch:jobs"


async def enqueue(order_id, pickup=None):
    fields = {"order_id": order_id}
    if pickup is not None:
        fields.update(lat=pickup[0], lng=pickup[1])
    try:
        await redis.xadd(STREAM, fields, maxlen=100000)
    except RedisError:
        logging.warning("Queue unavailable, sweeper will retry %s", order_id)
