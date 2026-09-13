"""基于 HTTPX 的受限 Web 读取 adapter。"""

from __future__ import annotations

from urllib.parse import urljoin

import httpx

from my_agent.tools.external_protocol import WebFetchResult
from my_agent.tools.network import validate_network_target


class HttpxWebClient:
    def __init__(
        self,
        *,
        allow_private_networks: bool = False,
        max_redirects: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._allow_private_networks = allow_private_networks
        self._max_redirects = max_redirects
        self._transport = transport

    async def fetch(self, url: str, *, timeout_seconds: float, max_bytes: int) -> WebFetchResult:
        current_url = url
        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            timeout=timeout_seconds,
            trust_env=False,
            headers={"User-Agent": "my-agent/0.2 web-fetch"},
        ) as client:
            for redirect_count in range(self._max_redirects + 1):
                await validate_network_target(
                    current_url,
                    allow_private_networks=self._allow_private_networks,
                )
                async with client.stream("GET", current_url) as response:
                    if response.is_redirect:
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
                    encoding = response.encoding or "utf-8"
                    return WebFetchResult(
                        url=str(response.url),
                        status_code=response.status_code,
                        content_type=response.headers.get("content-type", ""),
                        body=bytes(raw).decode(encoding, errors="replace"),
                        truncated=truncated,
                    )
        raise RuntimeError("Web request did not produce a response.")
