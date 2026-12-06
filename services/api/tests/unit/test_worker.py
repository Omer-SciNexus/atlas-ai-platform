import asyncio
import subprocess
import sys

import pytest
import structlog

from app import worker
from app.core.config import Settings
from tests.support import make_settings


def test_worker_process_loads_every_table_its_foreign_keys_point_to() -> None:
    """The worker must load all models on its own, without the API routers.

    Run in a fresh interpreter: inside the test process other tests have already
    imported every model, which hides a missing import.
    """
    code = (
        "import app.worker\n"
        "from app.db.base import Base\n"
        "for table in Base.metadata.tables.values():\n"
        "    for fk in table.foreign_keys:\n"
        "        fk.column\n"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr


async def test_embedded_worker_logs_a_crash_at_once_and_starts_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = asyncio.Event()
    calls = 0

    async def flaky_run(settings: Settings, stop_event: asyncio.Event | None = None) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("database is down")
        stop.set()

    monkeypatch.setattr(worker, "run", flaky_run)
    monkeypatch.setattr(worker, "EMBEDDED_RESTART_SECONDS", 0.01)
    with structlog.testing.capture_logs() as logs:
        # A fresh logger: the module's own is cached on first use (cache_logger_on_first_use)
        # and keeps the processors it had then, so after any test that started the app it
        # would bypass the capture.
        monkeypatch.setattr(worker, "log", structlog.get_logger("atlas.worker"))
        await asyncio.wait_for(worker.run_embedded(make_settings(), stop), timeout=5)

    assert calls == 2
    crash = next(e for e in logs if e["event"] == "worker.crashed")
    assert crash["log_level"] == "error"


async def test_embedded_worker_returns_when_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def quiet_run(settings: Settings, stop_event: asyncio.Event | None = None) -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(worker, "run", quiet_run)
    await asyncio.wait_for(worker.run_embedded(make_settings(), asyncio.Event()), timeout=5)
    assert calls == 1
