from sqlalchemy import select

from app.db import Session
from app.errors import Problem
from app.models import Order, OrderEvent
from app.modules.tracking.sse import current

from .delay import reasons


async def bind(user, order_id):
    query = select(Order)
    if order_id:
        query = query.where(Order.id == str(order_id))
    if user.role != "admin":
        query = query.where(Order.customer_id == user.id)
    async with Session() as db:
        order = await db.scalar(query.order_by(Order.placed_at.desc()).limit(1))
        if not order:
            raise Problem(404, "ORDER_NOT_FOUND")
        timeline = list(
            await db.scalars(
                select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.at)
            )
        )
        reason = (await reasons(db, [order]))[order.id]
    tracking = await current(order)

    def get_order():
        """Return the authoritative status, payment state and total."""
        return {
            "status": order.status,
            "payment_status": order.payment_status,
            "total": float(order.total),
        }

    def get_timeline():
        """Return the history of order events."""
        return {"events": [{"type": e.type, "at": e.at.isoformat()} for e in timeline]}

    def get_rider_eta():
        """Return estimated seconds until delivery and whether a rider is assigned."""
        return {"eta_seconds": tracking["eta_seconds"], "assigned": bool(order.rider_id)}

    def get_delay_reason():
        """Return the deterministic reason for a delay."""
        return {"delay_reason": reason}

    return order.id, {f.__name__: f for f in (get_order, get_timeline, get_rider_eta, get_delay_reason)}
