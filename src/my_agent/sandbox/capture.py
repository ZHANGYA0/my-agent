"""Capture both process streams to temporary disk-backed buffers before result storage."""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast


class CaptureSink(Protocol):
    def write(self, chunk: bytes) -> None: ...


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

    async def drain(
        stream: asyncio.StreamReader, spool: Any, sink: CaptureSink | None
    ) -> None:
        while chunk := await stream.read(65_536):
            if sink is not None:
                sink.write(chunk)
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
            )
        )
        stderr_task = asyncio.create_task(
            drain(
                cast(asyncio.StreamReader, process.stderr),
                stderr_spool,
                stderr_sink,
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
            stdout_spool.read(),
            stderr_spool.read(),
            timed_out,
        )
