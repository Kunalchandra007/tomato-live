import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from app.config import settings
from app.db import engine
from app.errors import Problem, install_errors
from app.modules import admin, auth, eval, payments, support
from app.modules.dispatch.runtime import supervise
from app.modules.orders import routes as orders
from app.modules.riders import routes as riders
from app.modules.tracking import sse
from app.redis import redis


@asynccontextmanager
async def lifespan(app):
    await auth.seed_admin()
    tasks = []
    if settings.run_worker:
        tasks.append(asyncio.create_task(supervise()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await redis.aclose()
        await engine.dispose()


app = FastAPI(title="Tomato Live", version="1.0.0", lifespan=lifespan, redirect_slashes=False)
install_errors(app)
app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(riders.router)
app.include_router(admin.router)
app.include_router(support.router)
app.include_router(sse.router)
if settings.enable_eval_endpoints:
    app.include_router(eval.router)


@app.get("/health")
async def health():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await redis.ping()
    except Exception:
        raise Problem(503, "SERVICE_UNAVAILABLE")
    return {"ok": True}
