async def test_health_and_errors(client):
    assert (await client.get("/health")).json() == {"ok": True}
    assert (await client.get("/docs")).status_code == 200
    for response, status in [(await client.post("/health"), 405), (await client.get("/missing"), 404)]:
        assert response.status_code == status
        assert set(response.json()["error"]) == {"code", "message", "details", "request_id"}
