"""Tests for provider-agnostic process and stream helpers (manager._proc)."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from manager._proc import (
    DEFAULT_SUBPROCESS_STREAM_LIMIT,
    read_stream_line,
)


@pytest.mark.asyncio
async def test_read_stream_line_standard():
    reader = asyncio.StreamReader()
    reader.feed_data(b"hello world\n")
    reader.feed_eof()
    line = await read_stream_line(reader)
    assert line == b"hello world\n"


@pytest.mark.asyncio
async def test_read_stream_line_exceeding_default_limit():
    """A line larger than StreamReader limit must be read completely without
    LimitOverrunError or ValueError."""
    # Artificially tiny limit of 10 bytes
    reader = asyncio.StreamReader(limit=10)
    large_line = b"x" * 250 + b"\n"
    reader.feed_data(large_line)
    reader.feed_eof()

    line = await read_stream_line(reader)
    assert line == large_line
    assert len(line) == 251


@pytest.mark.asyncio
async def test_read_stream_line_multiple_lines_with_large_chunks():
    reader = asyncio.StreamReader(limit=20)
    line1 = b"short\n"
    line2 = b"A" * 150 + b"\n"
    line3 = b"short again\n"
    reader.feed_data(line1 + line2 + line3)
    reader.feed_eof()

    assert await read_stream_line(reader) == line1
    assert await read_stream_line(reader) == line2
    assert await read_stream_line(reader) == line3
    assert await read_stream_line(reader) == b""


@pytest.mark.asyncio
async def test_read_stream_line_incremental_data():
    """Data arriving in slow pieces that trigger 'Separator is not found,
    and chunk exceed the limit' before eventually finding the newline."""
    reader = asyncio.StreamReader(limit=10)

    async def feeder():
        reader.feed_data(b"0123456789")
        await asyncio.sleep(0.01)
        reader.feed_data(b"abcdefghij")
        await asyncio.sleep(0.01)
        reader.feed_data(b"final part\n")
        reader.feed_eof()

    task = asyncio.create_task(feeder())
    line = await read_stream_line(reader)
    await task
    assert line == b"0123456789abcdefghijfinal part\n"


@pytest.mark.asyncio
async def test_read_stream_line_eof_without_newline():
    reader = asyncio.StreamReader(limit=10)
    reader.feed_data(b"no newline at all")
    reader.feed_eof()

    line = await read_stream_line(reader)
    assert line == b"no newline at all"


@pytest.mark.asyncio
async def test_read_stream_line_duck_typed_mock():
    """Test doubles that only implement readline() must be awaited directly."""
    class SimpleFakeStream:
        def __init__(self, lines: list[bytes]) -> None:
            self._lines = list(lines)

        async def readline(self) -> bytes:
            return self._lines.pop(0) if self._lines else b""

    fake = SimpleFakeStream([b"line from mock\n"])
    line = await read_stream_line(fake)
    assert line == b"line from mock\n"


@pytest.mark.asyncio
async def test_read_stream_line_magic_mock():
    """MagicMock with async readline attribute must not crash on hasattr(readuntil)."""
    mock = MagicMock()

    async def fake_readline():
        return b"mock line\n"

    mock.readline = fake_readline
    line = await read_stream_line(mock)
    assert line == b"mock line\n"


def test_default_subprocess_stream_limit_value():
    assert DEFAULT_SUBPROCESS_STREAM_LIMIT >= 16 * 1024 * 1024
