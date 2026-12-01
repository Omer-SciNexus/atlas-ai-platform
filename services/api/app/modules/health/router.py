"""Liveness and readiness probes.

``/healthz`` says the process is up (no dependencies, so a database blip does not get the
container killed). ``/readyz`` says it can serve traffic, and the load balancer uses it.
"""

import asyncio
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import text

router = APIRouter(tags=["health"])

CheckStatus = Literal["ok", "error"]
# Redis is optional (docs/adr/0017): without it, its check is "disabled", not an error.
RedisStatus = Literal["ok", "error", "disabled"]


class HealthOut(BaseModel):
    status: CheckStatus
    version: str


class ReadyOut(BaseModel):
    status: CheckStatus
    checks: dict[str, RedisStatus]


@router.get("/healthz", response_model=HealthOut)
async def healthz(request: Request) -> HealthOut:
    return HealthOut(status="ok", version=request.app.version)


@router.get("/readyz", response_model=ReadyOut)
async def readyz(request: Request, response: Response) -> ReadyOut:
    async def select_one() -> None:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    async def check_db() -> CheckStatus:
        # The timeout covers getting a connection too: a full pool must not hang the probe.
        try:
            await asyncio.wait_for(select_one(), timeout=2)
            return "ok"
        except Exception:
            return "error"

    async def check_redis() -> RedisStatus:
        redis = request.app.state.redis
        if redis is None:
            return "disabled"
        try:
            await asyncio.wait_for(redis.ping(), timeout=2)
            return "ok"
        except Exception:
            return "error"

    db, cache = await asyncio.gather(check_db(), check_redis())
    checks: dict[str, RedisStatus] = {"database": db, "redis": cache}
    ok = all(v != "error" for v in checks.values())
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyOut(status="ok" if ok else "error", checks=checks)
