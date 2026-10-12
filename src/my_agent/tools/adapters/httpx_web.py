"""基于 HTTPX 的受限 Web 读取 adapter。"""

from __future__ import annotations

import io
from urllib.parse import urljoin

import httpx
from pypdf import PdfReader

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
        if result.status_code in range(200, 300) and (
            "pdf" in result.content_type.lower() or result.content.startswith(b"%PDF-")
        ):
            if result.truncated:
                raise ValueError(
                    "PDF exceeds max_bytes; retry with a higher bound if allowed, or use "
                    "web_download followed by inspect_file/search_workspace_text for bounded "
                    "local page reads. Do not keep increasing beyond the tool's byte limit."
                )
            reader = PdfReader(io.BytesIO(result.content))
            if reader.is_encrypted:
                raise ValueError("Encrypted Web PDFs are not supported.")
            if len(reader.pages) > 100:
                raise ValueError(
                    "Web PDF reading is limited to 100 pages. Use web_download to save the "
                    "approved public PDF in the workspace, then inspect_file or "
                    "search_workspace_text for bounded, paginated local reads. "
                    "This is a reading limit, not evidence that the source is unavailable."
                )
            pages: list[str] = []
            remaining = 500_000
            text_truncated = False
            for number, page in enumerate(reader.pages, start=1):
                extracted = f"Page {number}:\n{page.extract_text() or ''}"
                if len(extracted) > remaining:
                    pages.append(extracted[:remaining])
                    text_truncated = True
                    break
                pages.append(extracted)
                remaining -= len(extracted)
            return WebFetchResult(
                url=result.url,
                status_code=result.status_code,
                content_type="application/pdf",
                body="\n\n".join(pages),
                truncated=text_truncated,
                response_date=result.response_date,
                last_modified=result.last_modified,
                etag=result.etag,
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
            response_date=result.response_date,
            last_modified=result.last_modified,
            etag=result.etag,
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
                        response_date=response.headers.get("date"),
                        last_modified=response.headers.get("last-modified"),
                        etag=response.headers.get("etag"),
                    )
        raise RuntimeError("Web request did not produce a response.")
