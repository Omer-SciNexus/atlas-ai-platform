"""Parts of the ingestion pipeline that need no database. The queue itself is tested
against Postgres in tests/integration/test_ingestion_queue.py."""

import time

import pytest

from app.modules.ingestion import pipeline
from app.modules.ingestion.parsers import MARKDOWN, Block


async def test_parse_runs_the_parser() -> None:
    blocks = await pipeline._parse(b"# Title\n\nBody.", MARKDOWN, limit_seconds=5)
    assert blocks == [Block("Body.", heading="Title")]


async def test_a_parse_error_is_permanent() -> None:
    with pytest.raises(pipeline.PermanentIngestionError, match="No text"):
        await pipeline._parse(b"   ", MARKDOWN, limit_seconds=5)


async def test_a_parse_that_takes_too_long_is_a_permanent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow_parse(data: bytes, mime_type: str) -> list[Block]:
        time.sleep(0.5)
        return [Block("late")]

    monkeypatch.setattr(pipeline, "parse", slow_parse)
    with pytest.raises(pipeline.PermanentIngestionError, match="too long"):
        await pipeline._parse(b"x", MARKDOWN, limit_seconds=0.05)
