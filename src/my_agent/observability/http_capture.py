"""HTTPX transport tees: observe real SDK attempts without changing SDK results."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import httpx

from my_agent.observability.api_capture import (
    ApiCaptureStore,
    CaptureWriter,
    current_capture_store,
)


class _BodyCapture:
    def __init__(self, writer: CaptureWriter, encoding: str) -> None:
        self.writer = writer
        self.decoder: Any = None
        self.capture_failed = False
        if encoding not in {"", "identity"}:
            # A separate HTTPX decoder mirrors exactly the installed client's
            # gzip/deflate/br/zstd support, without consuming its decoder state.
            mirror = httpx.Response(
                200,
                headers={"content-encoding": encoding},
                stream=httpx.ByteStream(b""),
            )
            self.decoder = cast(Any, mirror)._get_content_decoder()

    def receive(self, chunk: bytes) -> None:
        if self.capture_failed:
            return
        try:
            self.writer.received(self.decoder.decode(chunk) if self.decoder else chunk)
        except Exception as error:
            self.capture_failed = True
            self.writer.metadata["capture_error"] = type(error).__name__
            self.writer.store.failure(error)

    def finish(self, state: str, error: BaseException | None = None) -> None:
        if self.decoder and not self.capture_failed:
            try:
                self.writer.received(self.decoder.flush())
            except Exception as capture_error:
                self.capture_failed = True
                self.writer.metadata["capture_error"] = type(capture_error).__name__
                self.writer.store.failure(capture_error)
        self.writer.finish("capture_failed" if self.capture_failed else state, error)


class _AsyncTee(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, capture: _BodyCapture) -> None:
        self.stream = stream
        self.capture = capture

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self.stream:
                self.capture.receive(chunk)
                yield chunk
        except BaseException as error:
            self.capture.finish(
                "cancelled" if isinstance(error, asyncio.CancelledError) else "read_failed", error
            )
            raise
        else:
            self.capture.finish("completed")

    async def aclose(self) -> None:
        try:
            await self.stream.aclose()
        finally:
            if not self.capture.writer.finished:
                self.capture.finish("closed_early")


class _SyncTee(httpx.SyncByteStream):
    def __init__(self, stream: httpx.SyncByteStream, capture: _BodyCapture) -> None:
        self.stream = stream
        self.capture = capture

    def __iter__(self) -> Iterator[bytes]:
        try:
            for chunk in self.stream:
                self.capture.receive(chunk)
                yield chunk
        except BaseException as error:
            self.capture.finish("read_failed", error)
            raise
        else:
            self.capture.finish("completed")

    def close(self) -> None:
        try:
            self.stream.close()
        finally:
            if not self.capture.writer.finished:
                self.capture.finish("closed_early")


class CapturingAsyncTransport(httpx.AsyncBaseTransport):
    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        *,
        store: ApiCaptureStore | None = None,
        provider: str = "http",
    ) -> None:
        self.inner, self.store, self.provider = inner, store, provider

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        store = self.store or current_capture_store()
        if store is None:
            return await self.inner.handle_async_request(request)
        writer = store.begin(
            method=request.method,
            url=str(request.url),
            headers=request.headers,
            body=await request.aread(),
            provider=self.provider,
        )
        try:
            response = await self.inner.handle_async_request(request)
        except BaseException as error:
            writer.finish(
                "cancelled" if isinstance(error, asyncio.CancelledError) else "send_failed", error
            )
            raise
        writer.headers(response.status_code, response.headers)
        if response.is_stream_consumed:
            writer.received(response.content)
            writer.finish("completed")
            return response
        response.stream = _AsyncTee(
            cast(httpx.AsyncByteStream, response.stream),
            _BodyCapture(writer, response.headers.get("content-encoding", "")),
        )
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class CapturingTransport(httpx.BaseTransport):
    def __init__(
        self,
        inner: httpx.BaseTransport,
        *,
        store: ApiCaptureStore | None = None,
        provider: str = "http",
    ) -> None:
        self.inner, self.store, self.provider = inner, store, provider

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        store = self.store or current_capture_store()
        if store is None:
            return self.inner.handle_request(request)
        writer = store.begin(
            method=request.method,
            url=str(request.url),
            headers=request.headers,
            body=request.read(),
            provider=self.provider,
        )
        try:
            response = self.inner.handle_request(request)
        except BaseException as error:
            writer.finish("send_failed", error)
            raise
        writer.headers(response.status_code, response.headers)
        if response.is_stream_consumed:
            writer.received(response.content)
            writer.finish("completed")
            return response
        response.stream = _SyncTee(
            cast(httpx.SyncByteStream, response.stream),
            _BodyCapture(writer, response.headers.get("content-encoding", "")),
        )
        return response

    def close(self) -> None:
        self.inner.close()


def capture_async_client(
    store: ApiCaptureStore | None = None,
    *,
    provider: str = "http",
    **kwargs: Any,
) -> httpx.AsyncClient:
    client = httpx.AsyncClient(**kwargs)
    # Preserve HTTPX's resolved proxy mounts, TLS and connection pool options.
    # Supplying a new transport during construction would disable env proxies.
    # This small HTTPX-0.28 integration seam is covered by transport tests.
    internals = cast(Any, client)
    internals._transport = CapturingAsyncTransport(
        internals._transport,
        store=store,
        provider=provider,
    )
    internals._mounts = {
        pattern: CapturingAsyncTransport(transport, store=store, provider=provider)
        if transport is not None
        else None
        for pattern, transport in internals._mounts.items()
    }
    if store is not None:
        store.clients.append(client)
    return client


def capture_sync_client(
    store: ApiCaptureStore | None = None,
    *,
    provider: str = "http",
    **kwargs: Any,
) -> httpx.Client:
    client = httpx.Client(**kwargs)
    internals = cast(Any, client)
    internals._transport = CapturingTransport(
        internals._transport,
        store=store,
        provider=provider,
    )
    internals._mounts = {
        pattern: CapturingTransport(transport, store=store, provider=provider)
        if transport is not None
        else None
        for pattern, transport in internals._mounts.items()
    }
    if store is not None:
        store.clients.append(client)
    return client
