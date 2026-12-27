from fastapi import APIRouter, Query
from sqlalchemy import text

from app.db import Session
from app.modules.dispatch.policies import pressure
from app.modules.dispatch.service import waiting
from app.security import Current, require

router = APIRouter(prefix="/api/admin", tags=["Operations"])


async def invariants():
    # Single statement keeps all four checks on the same MVCC snapshot.
    async with Session() as db:
        row = (
            (
                await db.execute(
                    text("""
            WITH reservations AS (
                SELECT rider_id FROM offers WHERE status = 'PENDING'
                UNION ALL
                SELECT rider_id FROM orders WHERE rider_id IS NOT NULL AND status IN ('READY','PICKED_UP')
            ), loads AS (SELECT rider_id, count(*) AS n FROM reservations GROUP BY rider_id)
            SELECT (SELECT count(*) FROM (
                SELECT order_id FROM offers WHERE status='ACCEPTED' GROUP BY order_id HAVING count(*)>1
            ) d) AS double_assignments,
            (SELECT count(*) FROM riders WHERE load > capacity OR load < 0) AS capacity_violations,
            (SELECT count(*) FROM riders LEFT JOIN loads ON rider_id=user_id
               WHERE load <> coalesce(n,0)) AS load_mismatches,
            (SELECT count(*) FROM offers f JOIN orders o ON o.id=f.order_id
               WHERE f.status='PENDING' AND o.status IN ('DELIVERED','CANCELLED')) AS terminal_pending
        """)
                )
            )
            .mappings()
            .one()
        )
    return {"ok": not any(row.values()), **row}


@router.get("/invariants")
async def check(user: Current):
    require(user, "admin")
    return await invariants()


@router.get("/metrics")
async def metrics(user: Current, sample: int = Query(300, ge=1, le=10000)):
    require(user, "admin")
    async with Session() as db:
        counts = await db.execute(text("SELECT status, count(*) FROM orders GROUP BY status"))
        # Compare timestamps from the same database clock. Include unoffered
        # orders in the sample count so missing observations remain visible.
        latency = (
            (
                await db.execute(
                    text("""
            WITH latest AS (
                SELECT id, ready_at FROM orders
                WHERE ready_at IS NOT NULL
                ORDER BY ready_at DESC, id LIMIT :sample
            ), delays AS (
                SELECT latest.id, EXTRACT(epoch FROM min(f.created_at)-latest.ready_at) AS seconds
                FROM latest LEFT JOIN offers f ON f.order_id = latest.id
                GROUP BY latest.id, latest.ready_at
            )
            SELECT count(*) AS orders, count(seconds) AS offered,
                   percentile_disc(0.50) WITHIN GROUP (ORDER BY seconds) AS p50_seconds,
                   percentile_disc(0.95) WITHIN GROUP (ORDER BY seconds) AS p95_seconds
            FROM delays
        """),
                    {"sample": sample},
                )
            )
            .mappings()
            .one()
        )
    return {"orders": dict(counts.all()), "ready_to_offer": dict(latency), **await pressure(waiting)}
