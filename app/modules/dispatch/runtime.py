"""Elect one worker supervisor across API processes sharing the database."""

import asyncio
import logging

from sqlalchemy import text

from app.db import engine

from . import sweeper, worker


async def supervise():
    while True:
        try:
            async with engine.connect() as conn:
                # A session lock leaves no long-running transaction open. Disconnect
                # the elected session on shutdown so the pool cannot retain its lock.
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                if await conn.scalar(text("SELECT pg_try_advisory_lock(8263025)")):
                    try:
                        async with asyncio.TaskGroup() as group:
                            for index in range(10):
                                group.create_task(worker.consume(index))
                            group.create_task(sweeper.run())
                            while True:
                                await asyncio.sleep(3)
                                await conn.execute(text("SELECT 1"))
                    finally:
                        await conn.invalidate()
        except Exception:
            logging.exception("Dispatch supervisor disconnected")
        await asyncio.sleep(2)
