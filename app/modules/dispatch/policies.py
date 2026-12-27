import time

from sqlalchemy import func, select

from app.config import settings
from app.db import Session
from app.models import Order, Rider
from app.modules.tracking.eta import haversine
from app.redis import redis


async def pressure(waiting):
    online = await redis.zrangebyscore(
        "riders:seen", time.time() - settings.rider_offline_seconds, "+inf"
    )
    async with Session() as db:
        queued = await db.scalar(select(func.count()).select_from(waiting().order_by(None).subquery()))
        free = (
            await db.scalar(
                select(func.sum(Rider.capacity - Rider.load)).where(Rider.user_id.in_(online))
            )
            if online
            else 0
        )
    return {"waiting_ready_orders": queued, "free_slots": free or 0, "surge": queued / max(free or 0, 1)}


async def prioritize(db, order, candidates, recent):
    # Read capacity for ranking only. The conditional UPDATE remains authoritative.
    ids = [rid for rid, _ in candidates if rid not in recent]
    free = set(
        await db.scalars(
            select(Rider.user_id).where(Rider.user_id.in_(ids), Rider.load < Rider.capacity)
        )
    )
    available = [(rid, d) for rid, d in candidates if rid in free]
    if len(available) < 2:
        return available
    close = [rid for rid, d in available if d <= available[0][1] + 300]
    if len(close) < 2:
        return available
    siblings = await db.execute(
        select(Order.rider_id, Order.drop_lat, Order.drop_lng).where(
            Order.rider_id.in_(close),
            Order.status == "READY",
            Order.restaurant_id == order.restaurant_id,
        )
    )
    batch = {
        rid
        for rid, lat, lng in siblings
        if haversine((lat, lng), (order.drop_lat, order.drop_lng)) <= 1500
    }
    return sorted(available, key=lambda candidate: candidate[0] not in batch)
