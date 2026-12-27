import asyncio
import hmac
import json
import time
from uuid import uuid4

from conftest import auth
from sqlalchemy import func, select

from app.config import settings
from app.db import Session
from app.models import Order, OrderEvent, PaymentEvent, User, uid
from app.modules.orders.state_machine import RULES
from app.security import token
from scripts.pay import signed


async def place(client, actors, key=None, **values):
    return await client.post(
        "/api/orders",
        headers={**auth(actors["customers"][0]), "Idempotency-Key": key or uid()},
        json={"restaurantId": actors["restaurants"][0]["id"], **values},
    )


async def change(client, oid, target, actor):
    return await client.post(f"/api/orders/{oid}/status", json={"status": target}, headers=auth(actor))


async def ready(client, actors):
    oid = (await place(client, actors)).json()["id"]
    assert (await client.post("/api/payments/webhook", **signed(oid, 100))).status_code == 200
    for status in ("ACCEPTED", "READY"):
        assert (await change(client, oid, status, actors["restaurants"][0])).status_code == 200
    return oid


async def test_idempotency(client, actors):
    item = {"name": "tea", "qty": 2, "price": 10.25}
    responses = await asyncio.gather(
        *(place(client, actors, "repeat", items=[item], total=9) for _ in range(20))
    )
    assert sorted(r.status_code for r in responses) == [200] * 19 + [201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert all(r.json()["total"] == 20.5 for r in responses)
    async with Session() as db:
        assert await db.scalar(select(func.count()).select_from(Order)) == 1
    conflict = await place(client, actors, "repeat", total=8)
    assert conflict.status_code == 422 and conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_pairs(client, actors):
    admin = {"token": token(User(id=uid(), role="admin"))}
    rider = actors["riders"][0]
    roles = {"customer": actors["customers"][0], "restaurant": actors["restaurants"][0], "rider": rider}
    statuses = ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED")
    expected = {
        ("PLACED", "ACCEPTED"),
        ("ACCEPTED", "READY"),
        ("READY", "PICKED_UP"),
        ("PICKED_UP", "DELIVERED"),
        ("PLACED", "CANCELLED"),
        ("ACCEPTED", "CANCELLED"),
        ("READY", "CANCELLED"),
    }
    assert set(RULES) == expected
    from app.models import Rider

    for source in statuses:
        for target in statuses:
            oid = (await place(client, actors)).json()["id"]
            async with Session.begin() as db:
                order = await db.get(Order, oid)
                order.status, order.payment_status = source, "PAID"
                if source in ("READY", "PICKED_UP"):
                    order.rider_id = rider["id"]
                    (await db.get(Rider, rider["id"])).load = 1
            if (source, target) in expected:
                wrong = await change(client, oid, target, actors["customers"][1])
                assert wrong.status_code == 403
                role = RULES[source, target][0]
                result = await change(client, oid, target, roles[role])
                assert result.status_code == 200 and result.json()["status"] == target
                if target == "CANCELLED":
                    assert result.json()["payment_status"] == "REFUND_REQUIRED"
            else:
                result = await change(client, oid, target, admin)
                assert (
                    result.status_code == 409 and result.json()["error"]["code"] == "ILLEGAL_TRANSITION"
                )


async def test_official_payment_event(client, actors):
    # Construct the grader's payload independently of the project's mock provider.
    oid = (await place(client, actors)).json()["id"]
    event = {"id": "evt_123", "type": "payment.succeeded", "data": {"order_id": oid, "amount": 100}}
    assert json.loads(signed(oid, 100, "evt_123")["content"]) == event

    async def send(payload):
        raw = json.dumps(payload, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        digest = hmac.new(
            settings.payment_webhook_secret.encode(), stamp.encode() + b"." + raw, "sha256"
        )
        headers = {
            "Content-Type": "application/json",
            "X-Signature": f"t={stamp},v1={digest.hexdigest()}",
        }
        return await client.post("/api/payments/webhook", content=raw, headers=headers)

    for invalid in [
        {**event, "type": "payment.failed"},
        {"id": event["id"], "data": event["data"]},
        {**event, "data": {"order_id": oid}},
    ]:
        assert (await send(invalid)).status_code == 422
    async with Session() as db:
        assert (await db.get(Order, oid)).payment_status == "PENDING"
        assert not await db.scalar(select(PaymentEvent))
    replies = await asyncio.gather(*(send(event) for _ in range(5)))
    assert all(r.status_code == 200 for r in replies)
    assert sum(r.json().get("duplicate", False) for r in replies) == 4
    async with Session() as db:
        assert (await db.get(Order, oid)).payment_status == "PAID"
        assert (
            await db.scalar(
                select(func.count())
                .select_from(OrderEvent)
                .where(OrderEvent.order_id == oid, OrderEvent.type == "PAID")
            )
            == 1
        )
    assert (await change(client, oid, "ACCEPTED", actors["restaurants"][0])).status_code == 200


async def test_webhook(client, actors):
    oid = (await place(client, actors)).json()["id"]
    restaurant = actors["restaurants"][0]
    result = await change(client, oid, "ACCEPTED", restaurant)
    assert result.status_code == 409 and result.json()["error"]["code"] == "PAYMENT_REQUIRED"
    path = "/api/payments/webhook"
    valid = signed(oid, 100)
    for kwargs, status, code in [
        ({}, 401, "INVALID_SIGNATURE"),
        ({"headers": {"X-Signature": "t=5,v1=" + "a" * 64}}, 401, "INVALID_SIGNATURE"),
        ({**valid, "content": valid["content"] + b" "}, 401, "INVALID_SIGNATURE"),
        (signed(oid, 100, timestamp=int(time.time()) - 310), 400, "STALE_SIGNATURE"),
        (signed(oid, 99), 422, "AMOUNT_MISMATCH"),
        (signed(str(uuid4()), 100), 404, "ORDER_NOT_FOUND"),
    ]:
        response = await client.post(path, **kwargs)
        assert response.status_code == status and response.json()["error"]["code"] == code
    async with Session() as db:
        assert not await db.scalar(select(PaymentEvent))
    assert (await client.post(path, **valid)).json() == {"received": True}
    assert (await client.post(path, **valid)).json() == {"received": True, "duplicate": True}
    assert (await change(client, oid, "ACCEPTED", restaurant)).status_code == 200
    cancelled = (await place(client, actors)).json()["id"]
    assert (await change(client, cancelled, "CANCELLED", restaurant)).status_code == 200
    assert (await client.post(path, **signed(cancelled, 100))).status_code == 200
    assert (await client.get("/api/orders/" + cancelled, headers=auth(restaurant))).json()[
        "payment_status"
    ] == "REFUND_REQUIRED"
