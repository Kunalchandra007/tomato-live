import math
import random

from fastapi import APIRouter
from sqlalchemy import insert

from app.db import Session
from app.models import Rider, User, uid
from app.schemas import Actors
from app.security import token

router = APIRouter(tags=["Evaluation"])


def nearby(center, meters):
    angle = random.uniform(0, math.tau)
    radius = random.random() ** 0.5 * meters / 111_320
    return dict(
        lat=max(-90, min(90, center.lat + radius * math.sin(angle))),
        lng=(
            center.lng + radius * math.cos(angle) / max(0.001, math.cos(math.radians(center.lat))) + 180
        )
        % 360
        - 180,
    )


@router.post("/api/eval/actors")
async def actors(body: Actors):
    result = {"riders": [], "restaurants": [], "customers": []}
    users, riders = [], []
    for group, rows in result.items():
        for _ in range(getattr(body, group)):
            user = User(id=uid(), role=group[:-1])
            row = {"id": user.id, "token": token(user)}
            values = {"id": user.id, "role": user.role}
            if user.role == "rider":
                row["capacity"] = body.rider_capacity
                riders.append({"user_id": user.id, "capacity": body.rider_capacity})
            else:
                values.update(nearby(body.near, 300 if user.role == "restaurant" else 2000))
            rows.append(row)
            users.append(values)
    async with Session.begin() as db:
        if users:
            await db.execute(insert(User), users)
        if riders:
            await db.execute(insert(Rider), riders)
    return result
