"""Shared counters and a small cache for the gateway: Redis when configured, else in memory.

Rate limits, daily budgets and cached replies need state that every API instance sees.
Redis is that state. A single instance (the free deploy) can keep it in the process instead,
so Redis is optional (docs/adr/0017).

If Redis is configured but down, the store raises ``CounterStoreUnavailableError`` and the
gateway lets the request through. A missing limit for a minute is better than refusing every
question because a cache is down; the budget is re-checked against the database.
"""

import time
from typing import Protocol

import redis.asyncio as redis
import structlog

log = structlog.get_logger(__name__)


class CounterStoreUnavailableError(Exception):
    pass


class CounterStore(Protocol):
    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int:
        """Add ``amount`` and return the new value. The key expires ``ttl_seconds`` after it
        is created."""
        ...

    async def get(self, key: str) -> int | None: ...

    async def set_if_missing(self, key: str, value: int, ttl_seconds: int) -> None: ...

    async def get_text(self, key: str) -> str | None: ...

    async def set_text(self, key: str, value: str, ttl_seconds: int) -> None: ...


class MemoryCounterStore:
    """For one process. Expired keys are removed when they are read or every 1000 writes."""

    def __init__(self) -> None:
        self._values: dict[str, tuple[int | str, float]] = {}
        self._writes = 0

    def _live(self, key: str) -> int | str | None:
        entry = self._values.get(key)
        if entry is None:
            return None
        value, expires = entry
        if expires <= time.monotonic():
            del self._values[key]
            return None
        return value

    def _write(self, key: str, value: int | str, expires: float) -> None:
        self._values[key] = (value, expires)
        self._writes += 1
        if self._writes % 1000 == 0:
            now = time.monotonic()
            for k in [k for k, (_, exp) in self._values.items() if exp <= now]:
                del self._values[k]

    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int:
        current = self._live(key)
        if current is None:
            value, expires = amount, time.monotonic() + ttl_seconds
        else:
            value, expires = int(current) + amount, self._values[key][1]
        self._write(key, value, expires)
        return value

    async def get(self, key: str) -> int | None:
        value = self._live(key)
        return None if value is None else int(value)

    async def set_if_missing(self, key: str, value: int, ttl_seconds: int) -> None:
        if self._live(key) is None:
            self._write(key, value, time.monotonic() + ttl_seconds)

    async def get_text(self, key: str) -> str | None:
        value = self._live(key)
        return None if value is None else str(value)

    async def set_text(self, key: str, value: str, ttl_seconds: int) -> None:
        self._write(key, value, time.monotonic() + ttl_seconds)


class RedisCounterStore:
    PREFIX = "atlas:"

    def __init__(self, client: "redis.Redis") -> None:
        self._redis = client

    async def incr(self, key: str, amount: int, ttl_seconds: int) -> int:
        try:
            pipe = self._redis.pipeline(transaction=True)
            pipe.incrby(self.PREFIX + key, amount)
            # NX: set the expiry only when the key is new, so a window does not slide.
            pipe.expire(self.PREFIX + key, ttl_seconds, nx=True)
            value, _ = await pipe.execute()
            return int(value)
        except redis.RedisError as exc:
            raise CounterStoreUnavailableError(type(exc).__name__) from exc

    async def get(self, key: str) -> int | None:
        try:
            value = await self._redis.get(self.PREFIX + key)
        except redis.RedisError as exc:
            raise CounterStoreUnavailableError(type(exc).__name__) from exc
        return None if value is None else int(value)

    async def set_if_missing(self, key: str, value: int, ttl_seconds: int) -> None:
        try:
            await self._redis.set(self.PREFIX + key, value, ex=ttl_seconds, nx=True)
        except redis.RedisError as exc:
            raise CounterStoreUnavailableError(type(exc).__name__) from exc

    async def get_text(self, key: str) -> str | None:
        try:
            value = await self._redis.get(self.PREFIX + key)
        except redis.RedisError as exc:
            raise CounterStoreUnavailableError(type(exc).__name__) from exc
        if value is None:
            return None
        return value.decode() if isinstance(value, bytes) else str(value)

    async def set_text(self, key: str, value: str, ttl_seconds: int) -> None:
        try:
            await self._redis.set(self.PREFIX + key, value, ex=ttl_seconds)
        except redis.RedisError as exc:
            raise CounterStoreUnavailableError(type(exc).__name__) from exc
