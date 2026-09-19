"""基于 HTTPX 的受限 Web 读取 adapter。"""

from __future__ import annotations

from urllib.parse import urljoin

import httpx

from my_agent.tools.external_protocol import WebDownloadResult, WebFetchResult
from my_agent.tools.network import validate_network_target


class HttpxWebClient:
    def __init__(
        self,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
        max_redirects: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains
        self._max_redirects = max_redirects
        self._transport = transport

    async def fetch(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_bytes: int,
        headers: dict[str, str] | None = None,
    ) -> WebFetchResult:
        result = await self._fetch_bytes(
            url,
            timeout_seconds=timeout_seconds,
            max_bytes=max_bytes,
            headers=headers,
        )
        encoding = (
            httpx.Response(
                result.status_code,
                content=result.content,
                headers={"content-type": result.content_type},
            ).encoding
            or "utf-8"
        )
        return WebFetchResult(
            url=result.url,
            status_code=result.status_code,
            content_type=result.content_type,
            body=result.content.decode(encoding, errors="replace"),
            truncated=result.truncated,
        )

    async def download(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_bytes: int,
    ) -> WebDownloadResult:
        return await self._fetch_bytes(
            url,
            timeout_seconds=timeout_seconds,
            max_bytes=max_bytes,
            headers=None,
        )

    async def _fetch_bytes(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_bytes: int,
        headers: dict[str, str] | None,
    ) -> WebDownloadResult:
        current_url = url
        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            timeout=timeout_seconds,
            trust_env=False,
            headers={"User-Agent": "my-agent/0.2 web-fetch", **(headers or {})},
        ) as client:
            for redirect_count in range(self._max_redirects + 1):
                await validate_network_target(
                    current_url,
                    allow_private_networks=self._allow_private_networks,
                    allowed_domains=self._allowed_domains,
                )
                async with client.stream("GET", current_url) as response:
                    if response.is_redirect:
                        if headers:
                            raise PermissionError(
                                "Authenticated Web requests cannot follow redirects."
                            )
                        location = response.headers.get("location")
                        if location is None or redirect_count >= self._max_redirects:
                            raise RuntimeError("Web redirect limit exceeded or location missing.")
                        current_url = urljoin(str(response.url), location)
                        continue
                    raw = bytearray()
                    truncated = False
                    async for chunk in response.aiter_bytes():
                        remaining = max_bytes - len(raw)
                        if remaining <= 0:
                            truncated = True
                            break
                        raw.extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            truncated = True
                            break
                    return WebDownloadResult(
                        url=str(response.url),
                        status_code=response.status_code,
                        content_type=response.headers.get("content-type", ""),
                        content=bytes(raw),
                        truncated=truncated,
                    )
        raise RuntimeError("Web request did not produce a response.")
