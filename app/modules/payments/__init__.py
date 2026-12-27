import hmac
import re
import time
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import Session
from app.errors import Problem
from app.models import OrderEvent, PaymentEvent
from app.modules.orders.state_machine import locked_order

router = APIRouter(tags=["Payments"])


class PaymentData(BaseModel):
    order_id: UUID
    amount: Decimal


class Payment(BaseModel):
    id: str = Field(min_length=1, max_length=255)
    type: Literal["payment.succeeded"]
    data: PaymentData


# Inline the nested schema because the raw webhook body is validated manually
# after signature verification, outside FastAPI's request body parser.
payment_schema = Payment.model_json_schema()
payment_schema["properties"]["data"] = payment_schema.pop("$defs")["PaymentData"]


@router.post(
    "/api/payments/webhook",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": payment_schema,
                    "example": {
                        "id": "evt_123",
                        "type": "payment.succeeded",
                        "data": {"order_id": "8fa66c08-9a54-49d3-a333-e1361b4f59d4", "amount": 100},
                    },
                }
            },
        }
    },
)
async def webhook(request: Request, x_signature: str | None = Header(None, alias="X-Signature")):
    raw = await request.body()
    match = re.fullmatch(r"t=([0-9]{1,16}),v1=([0-9a-fA-F]{64})", x_signature or "")
    if not match:
        raise Problem(401, "INVALID_SIGNATURE")
    timestamp, signature = match.groups()
    expected = hmac.digest(
        settings.payment_webhook_secret.encode(), timestamp.encode() + b"." + raw, "sha256"
    )
    if not hmac.compare_digest(expected, bytes.fromhex(signature)):
        raise Problem(401, "INVALID_SIGNATURE")
    if abs(int(time.time()) - int(timestamp)) > 300:
        raise Problem(400, "STALE_SIGNATURE")
    try:
        body = Payment.model_validate_json(raw)
    except ValidationError:
        raise Problem(422, "VALIDATION_ERROR")
    async with Session.begin() as db:
        order = await locked_order(db, str(body.data.order_id))
        if order.total != body.data.amount:
            raise Problem(422, "AMOUNT_MISMATCH")
        event = await db.scalar(
            insert(PaymentEvent)
            .values(event_id=body.id, order_id=order.id)
            .on_conflict_do_nothing()
            .returning(PaymentEvent.event_id)
        )
        if not event:
            return {"received": True, "duplicate": True}
        order.payment_status = "REFUND_REQUIRED" if order.status == "CANCELLED" else "PAID"
        db.add(OrderEvent(order_id=order.id, type=order.payment_status, data={"event_id": event}))
    return {"received": True}
