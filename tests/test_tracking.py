import asyncio
import json
import socket

import httpx
import uvicorn
from conftest import auth
from test_location import locate
from test_orders import change, ready

from app.main import app
from app.modules.dispatch.service import accept, dispatch
from app.redis import redis


async def test_tracking(actors, client):
    oid = await ready(client, actors)
    customer, rider = actors["customers"][0], actors["riders"][0]
    path = f"/api/orders/{oid}/track"
    assert (await client.get(path, headers=auth(actors["customers"][1]))).status_code == 403
    await locate(client, rider)
    config = uvicorn.Config(app, lifespan="off", access_log=False, log_level="warning", ws="none")
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    await asyncio.sleep(0.01)
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
                    async with http.stream("GET", path, params={"token": customer["token"]}) as response:
                        assert response.status_code == 200
                        assert response.headers["x-accel-buffering"] == "no"
                        lines = response.aiter_lines()

                        async def read(kind, status):
                            assert await anext(lines) == "event: " + kind
                            data = json.loads((await anext(lines)).removeprefix("data: "))
                            assert await anext(lines) == ""
                            assert set(data) == {"order_id", "rider", "eta_seconds", "at", "status"}
                            assert data["order_id"] == oid and data["status"] == status
                            return data

                        assert (await read("snapshot", "READY"))["eta_seconds"] >= 600
                        await accept(rider["id"], await dispatch(oid))
                        assert (await read("assigned", "READY"))["rider"]
                        await locate(client, rider, 28.601)
                        assert (await read("location", "READY"))["rider"]["lat"] == 28.601
                        await change(client, oid, "PICKED_UP", rider)
                        await read("status", "PICKED_UP")
                        await change(client, oid, "DELIVERED", rider)
                        assert (await read("status", "DELIVERED"))["eta_seconds"] == 0
                        assert await anext(lines, None) is None
        finally:
            server.should_exit = True
            await task
    assert not await redis.smembers(f"rider:{rider['id']}:orders")
