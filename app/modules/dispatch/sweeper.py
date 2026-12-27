import asyncio
import logging
import time
from sqlalchemy import select, func
from app.db import Session
from app.models import Offer
from app.modules.riders.location import remove_stale
from .service import expire, requeue_waiting


async def sweep():
    async with Session() as db:
        rows = (await db.execute(select(Offer.order_id, Offer.id).where(
            Offer.status == "PENDING", Offer.expires_at <= func.clock_timestamp()))).all()
    for start in range(0, len(rows), 10):
        await asyncio.gather(*(expire(*row) for row in rows[start:start+10]))
    await remove_stale()
    await requeue_waiting()


async def run():
    while True:
        started = time.monotonic()
        try:
            await sweep()
        except Exception:
            logging.exception("Sweep failed")
        await asyncio.sleep(max(0, 1 - (time.monotonic() - started)))
