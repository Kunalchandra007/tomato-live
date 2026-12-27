# Tomato Live

Food delivery dispatch, payments, live tracking and order support. Built with Python 3.12, FastAPI, PostgreSQL 16, Redis 7 and async SQLAlchemy.

[Live Swagger UI](https://tomato-live-production-fecfc949.up.railway.app/docs) · [Health](https://tomato-live-production-fecfc949.up.railway.app/health) · [OpenAPI](https://tomato-live-production-fecfc949.up.railway.app/openapi.json) · [CI](https://github.com/Kunalchandra007/tomato-live/actions)

**[Railway API base URL](https://tomato-live-production-fecfc949.up.railway.app)** — `https://tomato-live-production-fecfc949.up.railway.app`

The base URL and `/docs` both open Swagger UI. Append the API paths below directly to the base URL.

The public deployment is a grading environment. Use synthetic data only. The service exposes evaluation actors and accepts the assignment's mock payment signature.

## Run

With Docker Desktop or Docker Engine and Compose v2 running, use one command.

```sh
docker compose up -d --build --wait
```

The API is bound to localhost on port 8000. PostgreSQL and Redis bind to localhost on ports 55432 and 56379. Migrations run before Uvicorn starts. Compose enables evaluation actors and seeds the **local-only** account `admin@localhost.test` with password `local-admin-only`. Set overrides in an untracked `.env` using `.env.example`. The generated JWT signing key changes on container restart unless you set `JWT_SECRET`. Supply strong private values for the signing key, database and admin credentials before exposing any service. Evaluation mode and the mock provider secret are for controlled testing only.

### First delivery

1. In [Swagger UI](http://127.0.0.1:8000/docs), call `POST /api/eval/actors` with the payload below. Copy each actor's ID and token. Paste only the token into **Authorize** when changing roles.
2. As the rider, POST the coordinates in `near` to `/api/riders/{id}/location`. Repeat every five seconds to stay online.
3. As the customer, POST `{"restaurant_id":"<restaurant UUID>","items":[{"name":"Lunch","qty":2,"price":50}]}` to `/api/orders` with `Idempotency-Key: demo-1`. Keep the returned order ID.
4. Send the signed payment with `docker compose run --rm --no-deps api python scripts/pay.py <order_id> 100 --base-url http://api:8000`.
5. As the restaurant, POST `{"status":"ACCEPTED"}`, then `{"status":"READY"}`, to `/api/orders/{id}/status`.
6. As the rider, GET `/api/riders/{id}/offers` and POST to `/api/riders/{id}/offers/{offerId}/accept` within 30 seconds. POST `PICKED_UP` and then `DELIVERED` to the order status endpoint.
7. Sign in as admin and GET `/api/admin/invariants`. Expect `ok: true` and four zero counts.

```json
{"riders":1,"restaurants":1,"customers":1,"near":{"lat":28.6,"lng":77.2},"rider_capacity":2}
```

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the order sequence, concurrency guarantees, tracking data flow and failure recovery.

```mermaid
flowchart LR
  Client --> API[FastAPI]
  API -->|orders, offers, payments, events| PG[(PostgreSQL)]
  API -->|after READY commit| Jobs[Redis Stream]
  Jobs --> Workers[10 dispatch consumers]
  Workers -->|nearby and online| Geo[Redis GEO and seen timestamps]
  Workers -->|reserve slot under row lock| PG
  Sweep[1 second sweeper] -->|expire and release| PG
  Sweep -->|requeue waiting orders| Jobs
  Rider -->|location| API
  API -->|one pipeline| Geo
  Geo -->|location and ETA| PubSub[Redis Pub/Sub]
  PubSub --> SSE[Tracking stream]
  SSE --> Client
```

Compose runs three API processes. A PostgreSQL session advisory lock elects one worker supervisor. Each process has a pool of 20 connections with up to 10 overflow. The dispatcher acknowledges successful jobs and reclaims abandoned entries with XAUTOCLAIM. Redis can lose queued work. The sweeper discovers stranded READY orders from PostgreSQL, oldest first, and throttles repeated enqueues per order to two seconds.

### How do you prevent double assignment?

Dispatch, acceptance, cancellation and expiry lock the order first. Acceptance and expiry then lock the offer. The conditional update `UPDATE riders SET load = load + 1 WHERE user_id = :r AND load < capacity RETURNING user_id` reserves a rider slot atomically. Partial unique indexes enforce one PENDING and one ACCEPTED offer per order. A database check keeps load within capacity. Duplicate jobs recheck eligibility under lock. Acceptance converts a reservation into an assignment without incrementing load again.

### What if a rider accepts after the timeout?

The locked acceptance transaction compares expiry with PostgreSQL's `clock_timestamp()`. A late attempt receives 409 `OFFER_EXPIRED`, even before the sweeper has processed the row. The sweeper rechecks the pending offer, releases its slot once, and requeues the order. Riders offered this order in the last 120 seconds are skipped. Replaying a successful acceptance by the same rider returns 200.

### How do location writes scale?

Pings use a single Redis pipeline and no PostgreSQL writes. A Lua script updates GEO, last-seen scores and the position hash, then publishes a fresh ETA for each active order. Index operations cost O(log N), hash access costs O(1), and publication scales with the rider's active orders and subscribers. At 10,000 riders pinging every 5 seconds this is 2,000 pings/s. The current limit is a single `riders:geo` key per deployment. For larger fleets, partition by city or geohash, scale stateless APIs horizontally and move any future location history to a batched stream consumer. Location history is not stored.

## HTTP contract

Use `Authorization: Bearer <token>`. Actor tokens last 24 hours. Errors use `{"error":{"code":"...","message":"...","details":{},"request_id":"..."}}`.

| Method and path | Caller and behavior |
|---|---|
| GET `/health`, `/docs` | Public dependency health and OpenAPI UI |
| POST `/api/auth/register`, `/api/auth/login` | Email and password. Registration also accepts role, lat, lng and rider capacity. Admin comes only from environment settings. |
| POST `/api/eval/actors` | Public only with ENABLE_EVAL_ENDPOINTS. Returns customers, restaurants and offline riders. |
| POST `/api/orders` | Customer. Requires Idempotency-Key. Returns 201, 200 for a matching replay, 422 for conflicting reuse. |
| GET `/api/orders/{id}` | Owner, restaurant, assigned rider or admin. Includes payment status, rider, total and ETA. |
| POST `/api/orders/{id}/status` | Restaurant accepts paid orders and marks them ready. Assigned rider picks up and delivers. Customer can cancel before READY. Restaurant can cancel through READY. Admin can perform any legal transition. |
| POST `/api/riders/{id}/location` | Matching rider sends lat and lng. Online for 60 seconds after a ping. |
| GET `/api/riders/{id}/offers` | Matching rider receives unexpired pending offer_id and order_id pairs. |
| POST `/api/riders/{id}/offers/{offerId}/accept` | Matching rider accepts an available offer. |
| GET `/api/orders/{id}/track` | Owner or admin. Event stream below. |
| POST `/api/payments/webhook` | Signed `payment.succeeded` event with an event ID and nested order data. Replays have no payment side effects. |
| POST `/api/support/ask` | Customer or admin sends question and optional order_id. Returns answer, order_id, status, delay_reason, tools_used and fallback. |
| GET `/api/admin/delays` | Active delayed orders and counts per reason. |
| GET `/api/admin/metrics` | Order counts, online free slots, waiting orders and surge. The `ready_to_offer` object reports database latency for the most recent READY transitions. Use `?sample=300` to select the latest 300 orders. |
| GET `/api/admin/invariants` | Double assignments, capacity violations, load mismatches and terminal orders with pending offers. |

### Payment event

The mock provider, simulator and webhook use the assignment's event format as of version 1.0.3.

```json
{
  "id": "evt_123",
  "type": "payment.succeeded",
  "data": {"order_id": "8fa66c08-9a54-49d3-a333-e1361b4f59d4", "amount": 100}
}
```

Sign the exact bytes sent over HTTP, including whitespace. Invalid signatures return 401 and stale signatures return 400. A valid, repeated event ID receives HTTP 200 with `{"received":true,"duplicate":true}`. Only the first successful event is applied. Missing or unsupported event types return 422 and cannot unlock acceptance.

### Live events

Open a stream before accepting an offer. Browser EventSource clients can use `?token=`. The container disables access logs. Redact the query string in any upstream proxy logs.

```sh
curl -N -H "Authorization: Bearer $CUSTOMER_TOKEN" "http://127.0.0.1:8000/api/orders/$ORDER_ID/track"
```

The server subscribes before reading the snapshot, releases database connections before yielding, and sends an idle heartbeat every 15 seconds. Events are `snapshot`, `status`, `assigned` and `location`. Each data object contains `order_id`, `status`, `rider` (lat/lng or null), `eta_seconds` and UTC `at`. Delivery ends with ETA 0 and cancellation with null. Both close the stream.

ETA uses haversine distance times 1.3 at 6 m/s. Before assignment the estimate includes 600 seconds. Before pickup it includes travel to the restaurant and a 60-second handover. Earlier assigned drops count toward later estimates.

### Assumptions and configuration

- Accept restaurant_id or restaurantId. Compute the amount from items when supplied, otherwise use total or 100. Accept drop, dropoff or delivery_location and default to the customer's coordinates. Missing required coordinates return 422. Unknown fields are ignored.
- A valid payment unlocks restaurant acceptance without changing the order status. Cancellation of a paid order and payment after cancellation both require a refund. X-Signature has the form `t=<unix>,v1=<hex>` using HMAC-SHA256 over the timestamp, a dot and the exact raw JSON bytes. Maximum clock skew is 300 seconds.
- Support defaults to the customer's most recent order. Admin can access all orders. The model can only call zero-argument tools scoped to the resolved order. Missing key, timeout, quota failure or conflicting status triggers the deterministic fallback. Set GEMINI_API_KEY and optionally GEMINI_MODEL (default `gemini-3.5-flash-lite`). The client checks model availability before generation. On Railway, version 1.0.1 returned the delivered status using `get_order` with `fallback: false`.
- Payment pending is immediate. Restaurant, kitchen, dispatch and transit thresholds default to 300, 1200, 30 and 1800 seconds. See `.env.example` for overrides.
- An online rider within 5 km is eligible. Same-restaurant assignments before pickup get preference when drops are within 1.5 km and the rider is at most 300 m farther than the nearest eligible candidate. Above 1.5 waiting orders per available slot the radius grows by 50%. Fixed windows allow 20 support requests/min/user, 10 logins/min/IP and 5 pings/s/rider. Creation and webhook requests have no rate limit.

## Tests and simulation

The integration suite creates and drops a uniquely named PostgreSQL database. It requires CREATEDB and an empty, dedicated Redis database 15. Run these commands after starting Compose. GitHub Actions runs the suite on every push.

```sh
docker compose run --rm --no-deps api python -m pytest -q
docker compose run --rm --no-deps -e RACE_RUNS=20 api python -m pytest -q
docker compose run --rm --no-deps api python scripts/simulate.py --base-url http://api:8000 --orders 300 --riders 100 --duration 120
```

For local Python, install `requirements.txt` in a Python 3.12 virtual environment. Use `python scripts/simulate.py --base-url http://127.0.0.1:8000` for the 200-order default. Use an isolated deployment for benchmarks. Let prior simulated riders go offline before repeating a run.

### Local load results

Docker Compose, three API processes, ten consumers, 100 simulated riders, capacity two, 30-second offer expiry, 120 seconds per run. These are local measurements. Latency runs from the start of the READY request until the simulator first observes an offer, including the one-second polling interval.

| Run | Orders | Assigned | Delivered | SSE completed | p50 | p95 | Errors | Invariant violations |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Mandatory features | 300 | 300 | 300 | 10 | 0.758 s | 1.618 s | 0 | 0 |
| Final build with batching, surge and rate limits | 300 | 300 | 300 | 10 | 0.615 s | 1.162 s | 0 | 0 |

The passing mandatory run included 36 intentionally ignored offers and 14 late attempts. Earlier trials missed the deadline or latency target. Switching the load client to aiohttp, distributing HTTP traffic across three processes, coalescing queue scans and scheduling creates during the first third of the window left time for expiry retries. The simulator fails on incomplete deliveries, missing streams, API errors, invariant violations or p95 at or above 3 seconds.

## Railway

To repeat the public test, set `ADMIN_EMAIL` and `ADMIN_PASSWORD` privately in the local environment to match the Railway service. Use an isolated evaluation window. The simulator creates test users and orders and leaves completed orders in the database.

```sh
python scripts/simulate.py --base-url https://tomato-live-production-fecfc949.up.railway.app --orders 300 --riders 100 --duration 120
```

| Version | Orders | Assigned | Delivered | SSE completed | p50 | p95 | Errors | Invariant violations |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1.0.0 | 300 | 300 | 300 | 10 | 2.192 s | 3.756 s | 0 | 0 |
| 1.0.1 | 300 | 300 | 299 | Unreported | Unreported | Unreported | Final audit timeout | 0 on recheck |
| **1.0.2** | **300** | **300** | **300** | **10** | **1.746 s** | **2.521 s** | **0** | **0** |

**Version 1.0.2 passed the live test.** The Docker client ran for 120 seconds against the public Railway domain with 100 riders. It intentionally ignored 36 offers and attempted 14 late accepts. All 300 deliveries completed within the window. PostgreSQL recorded 300 first offers with p50 of 0.051 s and p95 of 0.333 s. The public client observed p95 below the 3-second limit.

The first public run missed the client p95 target of 3 seconds. Version 1.0.1 reduced database work on the dispatch path and separated polling from GPS uploads. The Windows client timed out retrieving the final audit for that run. A follow-up query showed one order still at PICKED_UP. Version 1.0.2 retains the report on audit failure and counts failed audit attempts as errors.

The table uses client time from sending READY until observing the first offer over HTTPS. For diagnosis, the admin endpoint also measures time between PostgreSQL's `orders.ready_at` and the first `offers.created_at`. This excludes network and polling delay. For the 1.0.1 run, the database recorded 300 first offers with p50 of 0.060 s and p95 of 0.286 s. The simulator still enforces its original client-side target.

On the public deployment, a synthetic customer placed an order, replayed the same idempotency key, and paid through the signed webhook. The restaurant marked it ready and the rider accepted, picked up and delivered it. A concurrent `curl -N` connection received the snapshot, status changes, assignment and live positions before delivery. The stream closed with ETA zero. Support rejected a second customer's request for the order.

Deploy the Dockerfile as one service with PostgreSQL 16 and Redis 7. Set DATABASE_URL and REDIS_URL to the corresponding service references. Configure JWT_SECRET, ADMIN_EMAIL, ADMIN_PASSWORD, PAYMENT_WEBHOOK_SECRET, RUN_WORKER and ENABLE_EVAL_ENDPOINTS. For grading use the specified test webhook secret and enable evaluation actors. Set WEB_CONCURRENCY to suit available CPU and database connections. The image reads PORT, runs migrations and binds to all interfaces. Use `/health` for readiness.
