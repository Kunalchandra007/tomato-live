from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import func, select

from app.db import engine
from app.models import Offer
from app.modules.dispatch.service import accept
from app.schemas import Point
from app.security import Current, rider_only

from .location import ping

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{id}/location")
async def update_location(id: UUID, body: Point, user: Current):
    rider_only(user, id)
    await ping(user.id, body)
    return {"ok": True}


@router.get("/{id}/offers")
async def offers(id: UUID, user: Current):
    rider_only(user, id)
    # One read-only statement per poll, with no explicit BEGIN/ROLLBACK.
    async with engine.connect() as db:
        await db.execution_options(isolation_level="AUTOCOMMIT")
        rows = await db.execute(
            select(Offer.id, Offer.order_id)
            .where(
                Offer.rider_id == user.id,
                Offer.status == "PENDING",
                Offer.expires_at > func.clock_timestamp(),
            )
            .order_by(Offer.created_at)
        )
    return {"offers": [{"offer_id": key, "order_id": oid} for key, oid in rows]}


@router.post("/{id}/offers/{offerId}/accept")
async def take(id: UUID, offerId: UUID, user: Current):
    rider_only(user, id)
    order = await accept(user.id, str(offerId))
    return {"ok": True, "order_id": order.id, "rider_id": user.id}
