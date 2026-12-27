async def test_health_and_errors(client):
    home = await client.get("/")
    assert home.status_code == 200 and "SwaggerUIBundle" in home.text
    assert (await client.head("/")).status_code == 200
    spec = (await client.get("/openapi.json")).json()
    webhook = spec["paths"]["/api/payments/webhook"]["post"]
    body = webhook["requestBody"]["content"]["application/json"]["schema"]
    assert set(body["required"]) == {"id", "type", "data"}
    assert set(body["properties"]["data"]["required"]) == {"order_id", "amount"}
    assert (await client.get("/health")).json() == {"ok": True}
    assert (await client.get("/docs")).status_code == 200
    for response, status in [(await client.post("/health"), 405), (await client.get("/missing"), 404)]:
        assert response.status_code == status
        assert set(response.json()["error"]) == {"code", "message", "details", "request_id"}
