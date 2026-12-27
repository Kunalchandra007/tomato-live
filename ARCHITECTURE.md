# Tomato Live architecture

Tomato Live runs one FastAPI application with an asynchronous dispatch worker. PostgreSQL owns orders, rider capacity, offers, payment events and the audit trail. Redis stores recent rider positions, queues dispatch work and delivers tracking updates. Only a committed PostgreSQL transaction can reserve a slot or assign a rider.

See the [README](README.md) for setup, API examples and measured load results.

## From checkout to delivery

```mermaid
sequenceDiagram
    participant C as Customer
    participant A as FastAPI
    participant P as PostgreSQL
    participant Q as Redis
    participant W as Dispatch worker
    participant R as Rider
    C->>A: Place order with idempotency key
    A->>P: Commit key, PLACED order and event
    Note over A,P: Signed payment sets PAID. Restaurant accepts and marks READY.
    A->>P: Commit READY and audit event
    A->>Q: Enqueue dispatch job after commit
    W->>Q: Read job and find online riders near pickup
    W->>P: Lock order, reserve capacity and create PENDING offer
    W->>Q: Acknowledge job after processing
    R->>A: Poll offers and accept
    A->>P: Lock order then offer, commit assignment
    A->>Q: Cache route and publish assignment
    R->>A: Send position
    A->>Q: Update position and publish ETA
    Q-->>A: Order channel
    A-->>C: Server-sent location event
    R->>A: Mark PICKED_UP, then DELIVERED
    A->>P: Commit delivery and release capacity
    A-->>C: Final status with zero ETA
```

## Runtime and ownership

[Container startup](scripts/start.py) applies Alembic migrations before starting Uvicorn. [FastAPI's lifespan](app/main.py) seeds the configured admin and starts supervision when `RUN_WORKER=true`. A [PostgreSQL advisory lock](app/modules/dispatch/runtime.py) elects one supervisor across processes. It runs ten stream consumers and a sweeper. Losing the supervisor connection releases the election lock so another process can take over.

| Component | Responsibility |
|---|---|
| [Authentication](app/security.py) | Verify JWTs and enforce roles and rider identity. Order access also checks the relationship to that order. |
| [Order API](app/modules/orders/routes.py) | Store a customer-scoped idempotency key and request hash in the same transaction as the order. A matching retry returns the existing order. A conflicting retry returns 422. |
| [Payments](app/modules/payments/__init__.py) | Verify HMAC over the timestamp and raw bytes, check freshness, validate the event and amount, then deduplicate by event ID. A payment for a cancelled order requires a refund. |
| [State machine](app/modules/orders/state_machine.py) | Lock the order, check the actor and transition, and write the status and audit event together. Restaurant acceptance requires payment. Pickup requires assignment. |
| [Support](app/modules/support/tools.py) | Resolve the caller's order before exposing four zero-argument tools to Gemini. Status and delay reason come from application data. The [agent](app/modules/support/agent.py) falls back to a template on model errors, timeouts or conflicting status claims. |

## Dispatch and concurrency

The API enqueues work after READY commits. The [worker](app/modules/dispatch/worker.py) reads `dispatch:jobs` in the `dispatchers` consumer group. Delivery can repeat after a crash. The [dispatch transaction](app/modules/dispatch/service.py) handles two distinct races.

**Two workers, one order.** Each worker locks the order before making an offer. The second worker rechecks that the order is READY, unassigned and has no pending offer. Partial unique indexes in the [schema](app/models.py) allow at most one pending and one accepted offer per order.

**Two orders, one remaining rider slot.** Candidate selection can become stale. Each worker must reserve a slot with the following conditional update in the same transaction that inserts the offer.

```sql
UPDATE riders
SET load = load + 1
WHERE user_id = :rider_id AND load < capacity
RETURNING user_id;
```

If the update returns no row, the worker tries the next eligible rider. A database check enforces `0 <= load <= capacity`. For a rider with capacity two, one pending offer and one active assignment already consume both slots.

| Event | Change in rider load |
|---|---:|
| Create a pending offer | +1 |
| Accept the offer or pick up the order | 0 |
| Expire or cancel a pending offer | −1 |
| Deliver or cancel an assigned order | −1 |

**Late acceptance.** Acceptance and expiry lock the order before the offer. A pending offer expires after 30 seconds by PostgreSQL's clock. An acceptance after the deadline returns 409 `OFFER_EXPIRED` even before cleanup. The [sweeper](app/modules/dispatch/sweeper.py) rechecks the offer under lock, releases the slot once and enqueues another attempt. A rider offered the same order within 120 seconds is excluded. Repeating a successful acceptance by its rider returns success without reserving another slot.

**Candidate ranking.** Redis GEO returns up to 100 candidates in distance order within 5 km by default. The worker checks last-seen times and database capacity. [Batching](app/modules/dispatch/policies.py) can favor a rider with an uncollected order from the same restaurant when drops are within 1.5 km and pickup distance is at most 300 m beyond the nearest eligible rider. When waiting orders divided by available online slots exceeds 1.5, the search radius increases by 50% and the worker prioritizes older waiting orders. The denominator has a minimum of one.

## Location and tracking

[Location ingestion](app/modules/riders/location.py) validates coordinates and runs a Redis Lua script in one pipeline. It updates `riders:geo`, `riders:seen` and a position hash. For each active route it recomputes the moving leg and publishes an event on `order:{id}`. A ping performs no PostgreSQL writes. A rider silent for 60 seconds becomes ineligible at lookup time. The sweeper removes stale entries and the next ping restores eligibility.

The [SSE gateway](app/modules/tracking/sse.py) authorizes the owner or admin, subscribes before reading the snapshot, and closes database sessions before streaming. It sends a heartbeat after 15 idle seconds and closes after delivery or cancellation. [ETA](app/modules/tracking/eta.py) uses haversine distance multiplied by 1.3 at 6 m/s, with a 600-second allowance before assignment, a 60-second handover before pickup and earlier drops for batched routes.

At 10,000 riders sending a ping every five seconds, the service receives 2,000 pings per second. A single GEO index is the current scaling limit. A multi-city deployment could partition that index by city and move any future location history to a separate stream consumer.

## Failure recovery and verification

| Failure | Recovery or limitation |
|---|---|
| API commits READY but fails to enqueue | The sweeper scans PostgreSQL every second for unassigned READY orders without pending offers. It throttles repeat enqueues per order to two seconds. |
| Worker stops before acknowledgement | Another consumer can reclaim abandoned jobs with `XAUTOCLAIM`. Eligibility checks under the order lock protect repeated processing. |
| Redis loses data | PostgreSQL retains assignments and reservations. Pings restore location data and the sweeper recovers waiting work. Live positions and cached routes can be unavailable until refreshed. |
| Tracking connection drops | Reconnect for a fresh snapshot. Redis Pub/Sub does not replay missed events. |

[Admin invariants](app/modules/admin/__init__.py) check duplicate acceptances, capacity violations, incorrect rider loads and pending offers on terminal orders in one database snapshot. The [race tests](tests/test_dispatch.py) exercise competing requests. The [simulator](scripts/simulate.py) measures time through the first observed offer over HTTP. Admin metrics separately measure READY to first offer creation using the database clock.
