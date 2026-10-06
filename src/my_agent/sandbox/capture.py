"""Capture both process streams to temporary disk-backed buffers before result storage."""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast


class CaptureSink(Protocol):
    def write(self, chunk: bytes) -> None: ...


class _Preview:
    def __init__(self, limit: int = 4_096) -> None:
        self.limit = limit
        self.total_bytes = 0
        self._full = bytearray()
        self._head = bytearray()
        self._tail = bytearray()

    def add(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)
        if self.total_bytes <= self.limit:
            self._full.extend(chunk)
        else:
            self._full.clear()
        head_needed = max(0, self.limit // 2 - len(self._head))
        self._head.extend(chunk[:head_needed])
        self._tail.extend(chunk)
        if len(self._tail) > self.limit // 2:
            del self._tail[: -self.limit // 2]

    def render(self) -> bytes:
        if self.total_bytes <= self.limit:
            return bytes(self._full)
        return bytes(self._head) + b"\n[output omitted; use stream reference]\n" + bytes(self._tail)


async def capture_process_output(
    process: asyncio.subprocess.Process,
    *,
    stdin: bytes | None,
    timeout_seconds: float,
    terminate: Callable[[], Awaitable[None]],
    stdout_sink: CaptureSink | None = None,
    stderr_sink: CaptureSink | None = None,
) -> tuple[bytes, bytes, bool]:
    """Drain stdout and stderr concurrently; never discard bytes before tool capture."""

    if (
        getattr(process, "stdout", None) is None
        or getattr(process, "stderr", None) is None
        or not hasattr(process.stdout, "read")
        or not hasattr(process.stderr, "read")
        or not hasattr(process, "wait")
    ):
        # Test doubles and older adapters expose communicate() only.
        try:
            output = await asyncio.wait_for(process.communicate(stdin), timeout=timeout_seconds)
            if stdout_sink is not None:
                stdout_sink.write(output[0])
                stderr_sink.write(output[1])  # type: ignore[union-attr]
            return output[0], output[1], False
        except TimeoutError:
            await terminate()
            output = await process.communicate()
            if stdout_sink is not None:
                stdout_sink.write(output[0])
                stderr_sink.write(output[1])  # type: ignore[union-attr]
            return output[0], output[1], True
        except asyncio.CancelledError:
            await terminate()
            await process.communicate()
            raise

    stdout_preview = _Preview()
    stderr_preview = _Preview()

    async def drain(
        stream: asyncio.StreamReader, spool: Any, sink: CaptureSink | None, preview: _Preview
    ) -> None:
        while chunk := await stream.read(65_536):
            if sink is not None:
                sink.write(chunk)
                preview.add(chunk)
            else:
                spool.write(chunk)

    async def feed() -> None:
        if process.stdin is None:
            return
        try:
            if stdin is not None:
                process.stdin.write(stdin)
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    with (
        tempfile.SpooledTemporaryFile(max_size=1_000_000, mode="w+b") as stdout_spool,
        tempfile.SpooledTemporaryFile(max_size=1_000_000, mode="w+b") as stderr_spool,
    ):
        stdout_task = asyncio.create_task(
            drain(
                cast(asyncio.StreamReader, process.stdout),
                stdout_spool,
                stdout_sink,
                stdout_preview,
            )
        )
        stderr_task = asyncio.create_task(
            drain(
                cast(asyncio.StreamReader, process.stderr),
                stderr_spool,
                stderr_sink,
                stderr_preview,
            )
        )
        feed_task = asyncio.create_task(feed())
        wait_task = asyncio.create_task(process.wait())
        combined = asyncio.gather(stdout_task, stderr_task, feed_task, wait_task)
        timed_out = False
        try:
            await asyncio.wait_for(asyncio.shield(combined), timeout=timeout_seconds)
        except TimeoutError:
            timed_out = True
            await terminate()
            await combined
        except asyncio.CancelledError:
            await terminate()
            await combined
            raise
        stdout_spool.seek(0)
        stderr_spool.seek(0)
        return (
            stdout_preview.render() if stdout_sink is not None else stdout_spool.read(),
            stderr_preview.render() if stderr_sink is not None else stderr_spool.read(),
            timed_out,
        )
