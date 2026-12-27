import asyncio
import logging
import time

from sqlalchemy import func, select

from app.db import Session
from app.models import Offer
from app.modules.riders.location import remove_stale
from app.redis import redis

from .policies import pressure
from .service import expire, requeue_waiting, waiting


async def sweep():
    async with Session() as db:
        rows = (
            await db.execute(
                select(Offer.order_id, Offer.id).where(
                    Offer.status == "PENDING", Offer.expires_at <= func.clock_timestamp()
                )
            )
        ).all()
    for start in range(0, len(rows), 10):
        await asyncio.gather(*(expire(*row) for row in rows[start : start + 10]))
    await remove_stale()
    stats = await pressure(waiting)
    if stats["surge"] > 1.5:
        async with Session() as db:
            oldest = list(await db.scalars(waiting()))
        async with redis.pipeline() as pipe:
            pipe.set("dispatch:surge", "1", ex=3)
            pipe.delete("dispatch:priority")
            if oldest:
                pipe.zadd("dispatch:priority", {oid: i for i, oid in enumerate(oldest)})
                pipe.expire("dispatch:priority", 3)
            await pipe.execute()
    else:
        await redis.delete("dispatch:surge", "dispatch:priority")
    await requeue_waiting()


async def run():
    while True:
        started = time.monotonic()
        try:
            await sweep()
        except Exception:
            logging.exception("Sweep failed")
        await asyncio.sleep(max(0, 1 - (time.monotonic() - started)))
