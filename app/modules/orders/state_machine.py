from sqlalchemy import func, select, update

from app.errors import Problem
from app.models import Offer, Order, OrderEvent, Rider

RULES = {
    ("PLACED", "ACCEPTED"): ("restaurant",),
    ("ACCEPTED", "READY"): ("restaurant",),
    ("READY", "PICKED_UP"): ("rider",),
    ("PICKED_UP", "DELIVERED"): ("rider",),
    ("PLACED", "CANCELLED"): ("customer", "restaurant"),
    ("ACCEPTED", "CANCELLED"): ("customer", "restaurant"),
    ("READY", "CANCELLED"): ("restaurant",),
}


async def locked_order(db, order_id):
    order = await db.get(Order, order_id, with_for_update=True)
    if not order:
        raise Problem(404, "ORDER_NOT_FOUND")
    return order


def authorize(order, user, roles=("customer", "restaurant", "rider")):
    if user.role != "admin" and (user.role not in roles or getattr(order, user.role + "_id") != user.id):
        raise Problem(403, "FORBIDDEN")


async def release(db, rider_id):
    await db.execute(update(Rider).where(Rider.user_id == rider_id).values(load=Rider.load - 1))


async def transition(db, order_id, target, user):
    order = await locked_order(db, order_id)
    authorize(order, user)
    roles = RULES.get((order.status, target))
    if not roles:
        raise Problem(409, "ILLEGAL_TRANSITION")
    authorize(order, user, roles)
    if target == "ACCEPTED" and order.payment_status != "PAID":
        raise Problem(409, "PAYMENT_REQUIRED")
    if target == "PICKED_UP" and not order.rider_id:
        raise Problem(409, "ILLEGAL_TRANSITION")
    if target == "CANCELLED":
        if order.payment_status == "PAID":
            order.payment_status = "REFUND_REQUIRED"
        offer = await db.scalar(
            select(Offer).where(Offer.order_id == order_id, Offer.status == "PENDING").with_for_update()
        )
        if offer:
            offer.status = "CANCELLED"
            await release(db, offer.rider_id)
    if target in {"CANCELLED", "DELIVERED"} and order.rider_id:
        await release(db, order.rider_id)
    order.status = target
    setattr(order, target.lower() + "_at", func.clock_timestamp())
    db.add(OrderEvent(order_id=order_id, type=target, data={"actor_id": user.id}))
    return order
