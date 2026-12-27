from datetime import timedelta

from redis.exceptions import RedisError
from sqlalchemy import func, select, update

from app.config import settings
from app.db import Session
from app.errors import Problem
from app.models import Offer, Order, OrderEvent, Rider, uid
from app.modules.orders.state_machine import locked_order, release
from app.modules.riders.location import nearby
from app.modules.tracking.sse import publish
from app.redis import redis

from . import enqueue
from .policies import prioritize


def waiting():
    return (
        select(Order.id)
        .where(
            Order.status == "READY",
            Order.rider_id.is_(None),
            ~select(Offer.id).where(Offer.order_id == Order.id, Offer.status == "PENDING").exists(),
        )
        .order_by(Order.ready_at, Order.id)
    )


async def requeue_waiting():
    try:
        if not await redis.set("dispatch:scan", "1", nx=True, px=250):
            return
    except RedisError:
        return
    async with Session() as db:
        ids = (await db.scalars(waiting())).all()
    if ids:
        try:
            await redis.eval(
                """
                for _, id in ipairs(ARGV) do
                    if redis.call('SET','dispatch:retry:'..id,1,'NX','EX',2) then
                        redis.call('XADD',KEYS[1],'MAXLEN','~',100000,'*','order_id',id)
                    end
                end
                return #ARGV
            """,
                1,
                "dispatch:jobs",
                *ids,
            )
        except RedisError:
            return


async def dispatch(order_id, pickup=None):
    # The first job carries immutable pickup coordinates. Recovery jobs need
    # only an ID. In either case verify the pickup under the order lock.
    if pickup is None:
        async with Session() as db:
            pickup = (
                await db.execute(
                    select(Order.pickup_lat, Order.pickup_lng).where(
                        Order.id == order_id, Order.status == "READY", Order.rider_id.is_(None)
                    )
                )
            ).first()
    if not pickup:
        return
    surge = await redis.exists("dispatch:surge")
    candidates = await nearby(*pickup, settings.dispatch_radius_m * (1.5 if surge else 1))
    if not candidates:
        return
    async with Session.begin() as db:
        order = await db.get(Order, order_id, with_for_update=True)
        if not order or order.status != "READY" or order.rider_id:
            return
        if tuple(pickup) != (order.pickup_lat, order.pickup_lng):
            return
        history = (
            await db.execute(
                select(Offer.rider_id, Offer.status).where(
                    Offer.order_id == order_id,
                    (Offer.status == "PENDING")
                    | (Offer.created_at > func.clock_timestamp() - timedelta(seconds=120)),
                )
            )
        ).all()
        if any(status == "PENDING" for _, status in history):
            return
        recent = {rid for rid, _ in history}
        for rid, _ in await prioritize(db, order, candidates, recent):
            reserved = await db.scalar(
                update(Rider)
                .where(Rider.user_id == rid, Rider.load < Rider.capacity)
                .values(load=Rider.load + 1)
                .returning(Rider.user_id)
            )
            if reserved:
                offer_id = uid()
                db.add(
                    Offer(
                        id=offer_id,
                        rider_id=rid,
                        order_id=order_id,
                        expires_at=func.clock_timestamp()
                        + timedelta(seconds=settings.offer_ttl_seconds),
                    )
                )
                db.add(
                    OrderEvent(
                        order_id=order_id, type="OFFERED", data={"rider_id": rid, "offer_id": offer_id}
                    )
                )
                return offer_id


async def accept(rider_id, offer_id):
    async with Session.begin() as db:
        oid = await db.scalar(
            select(Offer.order_id).where(Offer.id == offer_id, Offer.rider_id == rider_id)
        )
        if not oid:
            raise Problem(404, "OFFER_NOT_FOUND")
        order = await locked_order(db, oid)
        offer = await db.get(Offer, offer_id, with_for_update=True)
        if offer.status == "ACCEPTED":
            return order
        if offer.status == "EXPIRED" or (
            offer.status == "PENDING"
            and await db.scalar(select(func.clock_timestamp())) >= offer.expires_at
        ):
            raise Problem(409, "OFFER_EXPIRED")
        if offer.status != "PENDING" or order.status != "READY" or order.rider_id:
            raise Problem(409, "OFFER_UNAVAILABLE")
        offer.status = "ACCEPTED"
        order.rider_id = rider_id
        order.assigned_at = func.clock_timestamp()
        db.add(OrderEvent(order_id=oid, type="ASSIGNED", data={"rider_id": rider_id}))
    await publish(order, "assigned")
    return order


async def expire(oid, offer_id):
    async with Session.begin() as db:
        await locked_order(db, oid)
        offer = await db.scalar(
            select(Offer)
            .where(
                Offer.id == offer_id,
                Offer.order_id == oid,
                Offer.status == "PENDING",
                Offer.expires_at <= func.clock_timestamp(),
            )
            .with_for_update()
        )
        if not offer:
            return False
        offer.status = "EXPIRED"
        await release(db, offer.rider_id)
        db.add(OrderEvent(order_id=oid, type="OFFER_EXPIRED", data={"offer_id": offer_id}))
    await enqueue(oid)
    return True
