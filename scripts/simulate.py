"""Black-box load test. Only uses the public HTTP contract."""

import argparse
import asyncio
import json
import math
import os
import random
from collections import Counter
from time import monotonic
from uuid import uuid4

import aiohttp

if __package__:
    from .pay import signed
else:
    from pay import signed


def bearer(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def percentile(values, fraction):
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 3) if values else None


class Simulation:
    def __init__(self, args, client):
        self.args = args
        self.client = client
        self.ready = {}
        self.offered = {}
        self.assigned = {}
        self.delivered = set()
        self.streams = set()
        self.seen = set()
        self.errors = Counter()
        self.tasks = set()
        self.rng = random.Random(42)
        # Keep response behavior independent of scheduling jitter in GPS updates.
        self.decisions = random.Random(42)
        self.double = 0
        self.ignored = self.late = 0

    async def request(self, method, path, actor=None, **kwargs):
        if actor:
            kwargs.setdefault("headers", {}).update(bearer(actor))
        if "content" in kwargs:
            kwargs["data"] = kwargs.pop("content")
        async with self.client.request(method, path, **kwargs) as response:
            response.raise_for_status()
            return await response.json()

    async def guarded(self, job):
        try:
            await job
        except aiohttp.ClientResponseError as exc:
            self.errors[f"{exc.request_info.method} {exc.status} {exc.message}"] += 1
        except Exception as exc:
            self.errors[type(exc).__name__ + ": " + str(exc)[:100]] += 1

    def launch(self, job):
        task = asyncio.create_task(self.guarded(job))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def status(self, oid, role, name):
        return await self.request("POST", f"/api/orders/{oid}/status", role, json={"status": name})

    async def track(self, oid, customer):
        events = set()
        async with self.client.get(
            f"/api/orders/{oid}/track",
            headers=bearer(customer),
            timeout=aiohttp.ClientTimeout(sock_read=25),
        ) as response:
            response.raise_for_status()
            async for raw in response.content:
                line = raw.decode().strip()
                if line.startswith("event: "):
                    events.add(line[7:])
                if line.startswith("data: "):
                    data = json.loads(line[6:])
                    if data["order_id"] != oid:
                        raise RuntimeError("Incorrect SSE order")
        if not {"snapshot", "status", "assigned", "location"} <= events:
            raise RuntimeError("Missing SSE " + repr(events))
        self.streams.add(oid)

    async def create(self, i):
        await asyncio.sleep(i * self.args.duration / (3 * self.args.orders))
        customer = self.actors["customers"][i]
        restaurant = self.actors["restaurants"][i % len(self.actors["restaurants"])]
        order = await self.request(
            "POST",
            "/api/orders",
            customer,
            headers={"Idempotency-Key": str(uuid4())},
            json={"restaurant_id": restaurant["id"]},
        )
        oid = order["id"]
        if i < 10:
            self.launch(self.track(oid, customer))
        await self.request("POST", "/api/payments/webhook", **signed(oid, order["total"]))
        await self.status(oid, restaurant, "ACCEPTED")
        self.ready[oid] = monotonic()
        await self.status(oid, restaurant, "READY")

    async def handle(self, rider, offer, late):
        oid = offer["order_id"]
        path = f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept"
        if late:
            await asyncio.sleep(self.args.ttl + 0.5)
            async with self.client.post(path, headers=bearer(rider)) as response:
                if response.status != 409 or (await response.json())["error"]["code"] != "OFFER_EXPIRED":
                    raise RuntimeError("Late acceptance was not rejected as expired")
            return
        await self.request("POST", path, rider)
        if oid in self.assigned and self.assigned[oid] != rider["id"]:
            self.double += 1
        self.assigned[oid] = rider["id"]
        await asyncio.sleep(2)
        await self.status(oid, rider, "PICKED_UP")
        await asyncio.sleep(5)
        await self.status(oid, rider, "DELIVERED")
        self.delivered.add(oid)

    async def poll(self, rider):
        result = await self.request("GET", f"/api/riders/{rider['id']}/offers", rider)
        for offer in result["offers"]:
            if offer["offer_id"] in self.seen or offer["order_id"] not in self.ready:
                continue
            self.seen.add(offer["offer_id"])
            self.offered.setdefault(offer["order_id"], monotonic())
            choice = self.decisions.random()
            if choice < 0.1:
                self.ignored += 1
                continue
            late = choice < 0.15
            self.late += int(late)
            self.launch(self.handle(rider, offer, late))

    async def ride(self, rider, i):
        await asyncio.sleep(i / self.args.riders)
        position = dict(
            lat=28.6 + self.rng.uniform(-0.012, 0.012), lng=77.2 + self.rng.uniform(-0.012, 0.012)
        )
        start = monotonic()
        tick = 0
        while True:
            if tick % 5 == 0:
                for key in position:
                    position[key] += self.rng.uniform(-0.0001, 0.0001)
                # Keep the poll schedule independent of network latency on GPS updates.
                self.launch(
                    self.request(
                        "POST", f"/api/riders/{rider['id']}/location", rider, json=position.copy()
                    )
                )
            await self.guarded(self.poll(rider))
            tick += 1
            await asyncio.sleep(max(0, start + tick - monotonic()))

    async def run(self):
        login = {
            "email": os.getenv("ADMIN_EMAIL") or "admin@localhost.test",
            "password": os.getenv("ADMIN_PASSWORD") or "local-admin-only",
        }
        admin = await self.request("POST", "/api/auth/login", json=login)
        self.actors = await self.request(
            "POST",
            "/api/eval/actors",
            json={
                "customers": self.args.orders,
                "restaurants": 10,
                "riders": self.args.riders,
                "rider_capacity": 2,
                "near": {"lat": 28.6, "lng": 77.2},
            },
        )
        start = monotonic()
        for i, rider in enumerate(self.actors["riders"]):
            self.launch(self.ride(rider, i))
        await asyncio.sleep(1.5)
        for i in range(self.args.orders):
            self.launch(self.create(i))
        while monotonic() - start < self.args.duration:
            elapsed = monotonic() - start
            await asyncio.sleep(min(15, self.args.duration - elapsed))
            print(
                f"{monotonic() - start:.1f}s ready={len(self.ready)} assigned={len(self.assigned)} "
                f"delivered={len(self.delivered)} errors={sum(self.errors.values())}",
                flush=True,
            )
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Open a fresh connection after cancelling the in-flight rider requests.
        # A failed final check must still produce a report and a nonzero exit.
        checks = {"ok": False}
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as audit:
                    url = self.args.base_url.rstrip("/") + "/api/admin/invariants"
                    async with audit.get(url, headers=bearer(admin)) as response:
                        response.raise_for_status()
                        checks = await response.json()
                break
            except (aiohttp.ClientError, TimeoutError) as exc:
                self.errors["invariant check: " + type(exc).__name__] += 1
                if attempt < 2:
                    await asyncio.sleep(1)
        latency = [seen - self.ready[oid] for oid, seen in self.offered.items()]
        report = dict(
            orders=len(self.ready),
            assigned=len(self.assigned),
            delivered=len(self.delivered),
            ignored=self.ignored,
            late=self.late,
            streams=len(self.streams),
            observed_double_assignments=self.double,
            **checks,
            p50_seconds=percentile(latency, 0.5),
            p95_seconds=percentile(latency, 0.95),
            errors=dict(self.errors),
        )
        print(json.dumps(report, indent=2))
        return int(
            not checks["ok"]
            or self.double
            or self.errors
            or len(self.delivered) != self.args.orders
            or len(self.streams) != min(self.args.orders, 10)
            or (report["p95_seconds"] or 0) >= 3
        )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--duration", type=float, default=120)
    parser.add_argument("--ttl", type=float, default=float(os.getenv("OFFER_TTL_SECONDS", 30)))
    args = parser.parse_args()
    async with aiohttp.ClientSession(
        base_url=args.base_url.rstrip("/") + "/",
        timeout=aiohttp.ClientTimeout(total=15),
        connector=aiohttp.TCPConnector(limit=300),
    ) as client:
        return await Simulation(args, client).run()


if __name__ == "__main__":
    try:
        import uvloop
    except ImportError:
        raise SystemExit(asyncio.run(main()))
    raise SystemExit(uvloop.run(main()))
