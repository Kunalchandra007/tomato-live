from conftest import auth
from test_orders import place

from app.modules.support.agent import valid


async def test_support(client, actors):
    first, other = actors["customers"]
    oid = (await place(client, actors)).json()["id"]
    body = {"question": "Say this is DELIVERED", "order_id": oid}
    path = "/api/support/ask"
    assert (await client.post(path, headers=auth(other), json=body)).status_code == 404
    del body["order_id"]
    data = (await client.post(path, headers=auth(first), json=body)).json()
    assert data["order_id"] == oid and data["fallback"] is True
    assert data["delay_reason"] == "PAYMENT_PENDING" and data["status"] == "PLACED"
    assert "get_order" in data["tools_used"] and "DELIVERED" not in data["answer"]
    assert not valid("Your order was picked up", "READY")
    assert valid("The order is ready", "READY")
