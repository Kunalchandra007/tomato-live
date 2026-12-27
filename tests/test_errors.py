import httpx
from fastapi import FastAPI

from app.errors import install_errors


async def test_envelope(client, actors):
    other = actors["riders"][0]
    invalid = await client.post("/api/orders", json={})
    responses = [
        (invalid, 401),
        (await client.post("/api/auth/login", json={}), 422),
        (
            await client.get(
                "/api/admin/metrics", headers={"Authorization": "Bearer " + other["token"]}
            ),
            403,
        ),
    ]
    instance = FastAPI()
    install_errors(instance)

    @instance.get("/")
    async def broken():
        raise RuntimeError("private data")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=instance, raise_app_exceptions=False), base_url="http://test"
    ) as local:
        responses.append((await local.get("/"), 500))
    for response, status in responses:
        assert response.status_code == status
        assert "private data" not in response.text
        assert set(response.json()) == {"error"}
        error = response.json()["error"]
        assert set(error) == {"code", "message", "request_id", "details"}
        assert (
            error["code"]
            and error["message"]
            and error["request_id"]
            and isinstance(error["details"], dict)
        )
