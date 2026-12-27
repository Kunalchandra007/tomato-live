from contextlib import asynccontextmanager
from fastapi import FastAPI
from sqlalchemy import text

from app.db import engine
from app.redis import redis
from app.errors import install_errors, Problem
from app.config import settings
from app.modules import auth, eval, orders, payments, riders


@asynccontextmanager
async def lifespan(app):
    await auth.seed_admin()
    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


app = FastAPI(title="Tomato Live", version="1.0.0", lifespan=lifespan, redirect_slashes=False)
install_errors(app)
app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(riders.router)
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
