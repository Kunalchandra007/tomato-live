import asyncio
import logging
import time

from redis.exceptions import ResponseError

from app.models import uid
from app.redis import redis

from . import STREAM
from .service import dispatch

GROUP = "dispatchers"


async def consume(index):
    name = f"{uid()}-{index}"
    last_claim = 0
    cursor = "0-0"
    while True:
        try:
            try:
                await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise
            while True:
                jobs = []
                if index == 0 and time.monotonic() - last_claim >= 5:
                    cursor, jobs, *_ = await redis.xautoclaim(
                        STREAM, GROUP, name, 15000, cursor, count=50
                    )
                    last_claim = time.monotonic()
                if not jobs:
                    result = await redis.xreadgroup(GROUP, name, {STREAM: ">"}, count=1, block=1000)
                    if not result:
                        continue
                    jobs = result[0][1]
                for key, fields in jobs:
                    older = await redis.zpopmin("dispatch:priority")
                    if older and older[0][0] != fields["order_id"]:
                        await dispatch(older[0][0])
                    pickup = None
                    if "lat" in fields and "lng" in fields:
                        pickup = (float(fields["lat"]), float(fields["lng"]))
                    await dispatch(fields["order_id"], pickup)
                    await redis.xack(STREAM, GROUP, key)
        except Exception:
            logging.exception("Dispatch consumer interrupted")
            await asyncio.sleep(1)
