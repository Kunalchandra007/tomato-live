from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def uid():
    return str(uuid4())


def pk():
    return Column(UUID(as_uuid=False), primary_key=True, default=uid)


def timestamp():
    return Column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)


class User(Base):
    __tablename__ = "users"
    id = pk()
    role = Column(
        String, CheckConstraint("role in ('customer','restaurant','rider','admin')"), nullable=False
    )
    email = Column(String, unique=True)
    password_hash = Column(String)
    lat = Column(Float)
    lng = Column(Float)
    created_at = timestamp()


class Rider(Base):
    __tablename__ = "riders"
    user_id = Column(ForeignKey("users.id"), primary_key=True)
    capacity = Column(Integer, nullable=False)
    load = Column(Integer, nullable=False, server_default="0")
    __table_args__ = (CheckConstraint("load >= 0 AND load <= capacity"),)


class Order(Base):
    __tablename__ = "orders"
    id = pk()
    customer_id = Column(ForeignKey("users.id"), nullable=False, index=True)
    restaurant_id = Column(ForeignKey("users.id"), nullable=False)
    rider_id = Column(ForeignKey("riders.user_id"), index=True)
    status = Column(String, nullable=False, server_default="PLACED", index=True)
    payment_status = Column(
        String,
        CheckConstraint("payment_status in ('PENDING','PAID','REFUND_REQUIRED')"),
        nullable=False,
        server_default="PENDING",
    )
    total = Column(Numeric(12, 2), nullable=False)
    items = Column(JSONB, nullable=False)
    pickup_lat = Column(Float, nullable=False)
    pickup_lng = Column(Float, nullable=False)
    drop_lat = Column(Float, nullable=False)
    drop_lng = Column(Float, nullable=False)
    placed_at = timestamp()
    accepted_at = Column(DateTime(timezone=True))
    ready_at = Column(DateTime(timezone=True))
    assigned_at = Column(DateTime(timezone=True))
    picked_up_at = Column(DateTime(timezone=True))
    delivered_at = Column(DateTime(timezone=True))
    cancelled_at = Column(DateTime(timezone=True))


class Offer(Base):
    __tablename__ = "offers"
    id = pk()
    order_id = Column(ForeignKey("orders.id"), nullable=False)
    rider_id = Column(ForeignKey("riders.user_id"), nullable=False, index=True)
    status = Column(
        String,
        CheckConstraint("status in ('PENDING','ACCEPTED','EXPIRED','CANCELLED')"),
        nullable=False,
        server_default="PENDING",
    )
    created_at = timestamp()
    expires_at = Column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        Index("one_pending", "order_id", unique=True, postgresql_where=text("status='PENDING'")),
        Index("one_accepted", "order_id", unique=True, postgresql_where=text("status='ACCEPTED'")),
        Index("offer_history", "order_id", "created_at"),
        Index("offer_expiry", "status", "expires_at"),
    )


class OrderEvent(Base):
    __tablename__ = "order_events"
    id = pk()
    order_id = Column(ForeignKey("orders.id"), nullable=False, index=True)
    type = Column(String, nullable=False)
    data = Column(JSONB, nullable=False, default=dict)
    at = timestamp()


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    customer_id = Column(ForeignKey("users.id"), primary_key=True)
    key = Column(String, primary_key=True)
    request_hash = Column(String, nullable=False)
    order_id = Column(ForeignKey("orders.id", deferrable=True, initially="DEFERRED"), nullable=False)


class PaymentEvent(Base):
    __tablename__ = "payment_events"
    event_id = Column(String, primary_key=True)
    order_id = Column(ForeignKey("orders.id"), nullable=False)
    received_at = timestamp()
