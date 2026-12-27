import json
import logging
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy import select

from app.db import Session
from app.errors import Problem
from app.models import Order
from app.modules.orders.state_machine import authorize
from app.redis import redis
from app.security import Current

from .eta import route, snapshot

router = APIRouter(tags=["Tracking"])
FINAL = {"DELIVERED", "CANCELLED"}


def frame(kind, data):
    return f"event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def active(rider_id):
    async with Session() as db:
        return list(
            await db.scalars(
                select(Order)
                .where(Order.rider_id == rider_id, Order.status.in_(["READY", "PICKED_UP"]))
                .order_by(Order.assigned_at, Order.id)
            )
        )


async def current(order):
    earlier = []
    if order.rider_id and order.status not in FINAL:
        for other in await active(order.rider_id):
            if other.id == order.id:
                break
            earlier.append(other)
    return await snapshot(order, earlier)


async def publish(order, kind):
    try:
        earlier = []
        if order.rider_id:
            rid = order.rider_id
            live = await active(rid)
            async with redis.pipeline() as pipe:
                if order.status in FINAL:
                    pipe.srem(f"rider:{rid}:orders", order.id)
                    pipe.delete(f"order:{order.id}:route")
                for i, item in enumerate(live):
                    lat, lng, remaining = route(item, live[:i])
                    pipe.sadd(f"rider:{rid}:orders", item.id)
                    pipe.hset(
                        f"order:{item.id}:route",
                        mapping={"status": item.status, "lat": lat, "lng": lng, "remaining": remaining},
                    )
                    if item.id == order.id:
                        earlier = live[:i]
                await pipe.execute()
        data = await snapshot(order, earlier)
        await redis.publish(f"order:{order.id}", frame(kind, data))
        return data
    except RedisError:
        logging.warning("Tracking unavailable for order %s", order.id)


async def stream(order_id):
    channel = f"order:{order_id}"
    async with redis.pubsub() as sub:
        await sub.subscribe(channel)
        await sub.get_message(timeout=3)
        async with Session() as db:
            order = await db.get(Order, order_id)
        yield frame("snapshot", await current(order))
        if order.status in FINAL:
            return
        while True:
            message = await sub.get_message(ignore_subscribe_messages=True, timeout=15)
            if not message:
                yield ": heartbeat\n\n"
                continue
            event = message["data"]
            yield event
            if json.loads(event.split("data: ", 1)[1])["status"] in FINAL:
                return


@router.get("/api/orders/{id}/track", response_class=StreamingResponse)
async def track(id: UUID, user: Current):
    async with Session() as db:
        order = await db.get(Order, str(id))
        if not order:
            raise Problem(404, "ORDER_NOT_FOUND")
        authorize(order, user, ("customer",))
    return StreamingResponse(
        stream(order.id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
