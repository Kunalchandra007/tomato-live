from datetime import UTC, datetime

from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.config import settings
from app.models import Offer
from app.redis import redis


def classify(order, expired, seen, now):
    def age(stamp):
        return (now - stamp).total_seconds() if stamp else 0

    if order.status == "CANCELLED":
        return "CANCELLED"
    if order.status == "DELIVERED":
        return "NOT_DELAYED"
    if order.payment_status == "PENDING":
        return "PAYMENT_PENDING"
    if order.status == "PLACED" and age(order.placed_at) > settings.restaurant_wait_seconds:
        return "RESTAURANT_NOT_ACCEPTED"
    if order.status == "ACCEPTED" and age(order.accepted_at) > settings.kitchen_seconds:
        return "KITCHEN_SLOW"
    if order.rider_id:
        if not seen or now.timestamp() - seen > settings.rider_offline_seconds:
            return "RIDER_OFFLINE"
        if order.status == "PICKED_UP" and age(order.picked_up_at) > settings.transit_seconds:
            return "SLOW_TRANSIT"
    elif order.status == "READY":
        if expired:
            return "RIDERS_NOT_RESPONDING"
        if age(order.ready_at) > settings.dispatch_wait_seconds:
            return "NO_RIDER_AVAILABLE"
    return "NOT_DELAYED"


async def reasons(db, orders):
    ready = [o.id for o in orders if o.status == "READY" and not o.rider_id]
    expired = (
        set(
            await db.scalars(
                select(Offer.order_id).where(
                    Offer.order_id.in_(ready),
                    (Offer.status == "EXPIRED")
                    | ((Offer.status == "PENDING") & (Offer.expires_at <= func.clock_timestamp())),
                )
            )
        )
        if ready
        else set()
    )
    riders = list({o.rider_id for o in orders if o.rider_id})
    try:
        seen = dict(zip(riders, await redis.zmscore("riders:seen", riders))) if riders else {}
    except RedisError:
        seen = {}
    now = datetime.now(UTC)
    return {o.id: classify(o, o.id in expired, seen.get(o.rider_id), now) for o in orders}
