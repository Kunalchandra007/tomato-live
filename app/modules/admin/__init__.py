from fastapi import APIRouter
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
async def metrics(user: Current):
    require(user, "admin")
    async with Session() as db:
        counts = await db.execute(text("SELECT status, count(*) FROM orders GROUP BY status"))
    return {"orders": dict(counts.all()), **await pressure(waiting)}
