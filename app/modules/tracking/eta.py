import math
from datetime import UTC, datetime

from redis.exceptions import RedisError

from app.redis import redis


def haversine(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    return 12742000 * math.asin(min(1, math.sqrt(h)))


def route(order, earlier=()):
    pickup = (order.pickup_lat, order.pickup_lng)
    stops = [(o.drop_lat, o.drop_lng) for o in earlier] + [(order.drop_lat, order.drop_lng)]
    if order.status != "PICKED_UP":
        stops.insert(0, pickup)
    remaining = sum(haversine(a, b) for a, b in zip(stops, stops[1:])) * 1.3 / 6
    if order.status != "PICKED_UP":
        remaining += 60 if order.rider_id else 600
    return (*stops[0], remaining)


async def snapshot(order, earlier=(), position=None):
    if position is None and order.rider_id:
        try:
            position = await redis.hgetall(f"rider:{order.rider_id}:pos")
        except RedisError:
            position = None
    rider = {k: float(position[k]) for k in ("lat", "lng")} if position else None
    lat, lng, seconds = route(order, earlier)
    if rider:
        seconds += haversine((rider["lat"], rider["lng"]), (lat, lng)) * 1.3 / 6
    eta = (
        None if order.status == "CANCELLED" else 0 if order.status == "DELIVERED" else int(seconds + 0.5)
    )
    return {
        "order_id": order.id,
        "status": order.status,
        "rider": rider,
        "eta_seconds": eta,
        "at": datetime.now(UTC).isoformat(),
    }
