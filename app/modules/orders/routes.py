import hashlib
import json
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Header, Response
from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy.dialects.postgresql import insert

from app.db import Session
from app.errors import Problem
from app.models import IdempotencyKey, Order, OrderEvent, User, uid
from app.modules.dispatch import enqueue
from app.modules.tracking.sse import current, publish
from app.schemas import Point
from app.security import Current, require

from .state_machine import authorize, transition

router = APIRouter(prefix="/api/orders", tags=["Orders"])


class Item(BaseModel):
    name: str
    qty: int = Field(gt=0, le=1000000)
    price: Decimal = Field(ge=0, decimal_places=2, max_digits=12)


class CreateOrder(BaseModel):
    restaurant_id: UUID = Field(validation_alias=AliasChoices("restaurant_id", "restaurantId"))
    items: list[Item] | None = None
    total: Decimal | None = None
    drop: Point | None = Field(
        None, validation_alias=AliasChoices("drop", "dropoff", "delivery_location")
    )


class Status(BaseModel):
    status: str = Field(examples=["READY"])


async def describe(order, tracking=None):
    fields = {
        key: getattr(order, key)
        for key in (
            "id",
            "status",
            "customer_id",
            "restaurant_id",
            "payment_status",
            "rider_id",
            "total",
            "items",
        )
    }
    fields["eta_seconds"] = (tracking or await current(order))["eta_seconds"]
    return fields


async def create(db, body, key, customer):
    digest = hashlib.sha256(
        json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()
    ).hexdigest()
    order_id = uid()
    inserted = await db.scalar(
        insert(IdempotencyKey)
        .values(customer_id=customer.id, key=key, order_id=order_id, request_hash=digest)
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.order_id)
    )
    if not inserted:
        record = await db.get(IdempotencyKey, (customer.id, key))
        if record.request_hash != digest:
            raise Problem(422, "IDEMPOTENCY_KEY_REUSED")
        return await db.get(Order, record.order_id), False

    restaurant = await db.get(User, str(body.restaurant_id))
    if not restaurant or restaurant.role != "restaurant":
        raise Problem(404, "RESTAURANT_NOT_FOUND")
    drop = body.drop or await db.get(User, customer.id)
    if None in (restaurant.lat, restaurant.lng, drop.lat, drop.lng):
        raise Problem(422, "LOCATION_REQUIRED")
    total = body.total if body.total is not None else Decimal(100)
    if body.items is not None:
        total = sum((item.price * item.qty for item in body.items), Decimal(0))
    if total < 0 or total >= 10**10 or total != total.quantize(Decimal(".01")):
        raise Problem(422, "INVALID_TOTAL")
    order = Order(
        id=order_id,
        restaurant_id=restaurant.id,
        customer_id=customer.id,
        pickup_lat=restaurant.lat,
        pickup_lng=restaurant.lng,
        drop_lat=drop.lat,
        drop_lng=drop.lng,
        total=total,
        items=[{**i.model_dump(), "price": float(i.price)} for i in body.items or []],
    )
    db.add(order)
    await db.flush()
    db.add(OrderEvent(order_id=order_id, type="PLACED"))
    return order, True


@router.post("", status_code=201)
async def place(
    body: CreateOrder,
    user: Current,
    response: Response,
    idempotency_key: str = Header(min_length=1, max_length=255),
):
    require(user, "customer")
    async with Session.begin() as db:
        order, created = await create(db, body, idempotency_key, user)
    response.status_code = 201 if created else 200
    return await describe(order)


@router.get("/{id}")
async def read_order(id: UUID, user: Current):
    async with Session() as db:
        order = await db.get(Order, str(id))
        if not order:
            raise Problem(404, "ORDER_NOT_FOUND")
        authorize(order, user)
    return await describe(order)


@router.post("/{id}/status")
async def change_status(id: UUID, body: Status, user: Current):
    async with Session.begin() as db:
        order = await transition(db, str(id), body.status, user)
    tracking = await publish(order, "status")
    if order.status == "READY":
        await enqueue(order.id, (order.pickup_lat, order.pickup_lng))
    if order.status in {"CANCELLED", "DELIVERED"}:
        from app.modules.dispatch.service import requeue_waiting

        await requeue_waiting()
    return await describe(order, tracking)
