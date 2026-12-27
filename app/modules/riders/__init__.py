from uuid import UUID
from fastapi import APIRouter
from app.schemas import Point
from app.security import Current, rider_only
from .location import ping

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{id}/location")
async def location(id: UUID, body: Point, user: Current):
    rider_only(user, id)
    await ping(user.id, body)
    return {"ok": True}
