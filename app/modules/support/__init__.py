from collections import Counter
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.db import Session
from app.limits import check_limit
from app.models import Order
from app.security import Current, require

from .agent import answer
from .delay import reasons
from .tools import bind

router = APIRouter(tags=["Support"])


class Question(BaseModel):
    order_id: UUID | None = None
    question: str = Field(min_length=1, max_length=4000, examples=["When will my order arrive?"])


@router.post("/api/support/ask")
async def ask(body: Question, user: Current):
    require(user, "customer", "admin")
    await check_limit(f"support:{user.id}", 20)
    order_id, tools = await bind(user, body.order_id)
    return await answer(body.question, order_id, tools)


@router.get("/api/admin/delays")
async def delays(user: Current):
    require(user, "admin")
    async with Session() as db:
        active = list(
            await db.scalars(select(Order).where(Order.status.not_in(["CANCELLED", "DELIVERED"])))
        )
        codes = await reasons(db, active)
    rows = [
        {"order_id": o.id, "status": o.status, "delay_reason": codes[o.id]}
        for o in active
        if codes[o.id] != "NOT_DELAYED"
    ]
    return {"orders": rows, "counts": Counter(row["delay_reason"] for row in rows)}
