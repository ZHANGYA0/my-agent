"""Exa Search API adapter behind the project's WebSearchClient port."""

from __future__ import annotations

import html
import json
import re
from typing import Any, cast

import httpx

from my_agent.observability.http_capture import capture_async_client
from my_agent.tools.external_protocol import WebSearchHit, WebSearchResult
from my_agent.tools.failures import PublicToolError, ToolFailureCode, http_failure
from my_agent.tools.network import validate_http_url, validate_network_target
from my_agent.tools.retrieval_feedback import RetrievalService, retrieval_transport_error

EXA_SEARCH_URL = "https://api.exa.ai/search"
_MAX_RESPONSE_BYTES = 1_000_000
_HTML_TAG = re.compile(r"<[^>]+>")


class ExaSearchClient:
    """Search Exa without exposing its API key to the model or tool output."""

    def __init__(
        self,
        api_key: str,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Exa search requires an API key.")
        self._api_key = api_key
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        language: str | None,
        timeout_seconds: float,
    ) -> WebSearchResult:
        # Exa has no language filter. Keep the query verbatim instead of silently
        # rewriting its meaning; language remains part of the common tool schema.
        del language
        await validate_network_target(
            EXA_SEARCH_URL,
            allow_private_networks=self._allow_private_networks,
            allowed_domains=self._allowed_domains,
        )
        try:
            async with capture_async_client(
                provider="exa-search",
                transport=self._transport,
                follow_redirects=False,
                timeout=timeout_seconds,
                trust_env=False,
            ) as client:
                async with client.stream(
                    "POST",
                    EXA_SEARCH_URL,
                    headers={"x-api-key": self._api_key},
                    json={
                        "query": query,
                        "type": "auto",
                        "numResults": max_results,
                        "contents": {"highlights": True},
                    },
                ) as response:
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise PublicToolError(ToolFailureCode.RESPONSE_TOO_LARGE)
                        raw.extend(chunk)
                    if response.status_code != 200:
                        raise http_failure(
                            response.status_code,
                            body=raw.decode(response.encoding or "utf-8", errors="replace"),
                            content_type=response.headers.get("content-type", ""),
                            allow_source_details=True,
                            secret_values=(self._api_key,),
                        )
        except httpx.RequestError as error:
            raise retrieval_transport_error(RetrievalService.EXA, error) from None

        try:
            payload: Any = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE) from error
        document = cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
        raw_results = document.get("results")
        if not isinstance(raw_results, list):
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE)
        hits: list[WebSearchHit] = []
        for raw_item in cast(list[Any], raw_results):
            if not isinstance(raw_item, dict):
                continue
            item = cast(dict[str, Any], raw_item)
            url = item.get("url")
            if not isinstance(url, str):
                continue
            try:
                validate_http_url(url)
            except ValueError:
                continue
            title = _plain_text(item.get("title"), maximum=500) or url[:500]
            highlights = item.get("highlights")
            snippet_source: object = item.get("summary") or item.get("text")
            if isinstance(highlights, list):
                excerpt = " ".join(
                    value for value in cast(list[Any], highlights) if isinstance(value, str)
                )
                if excerpt:
                    snippet_source = excerpt
            hits.append(
                WebSearchHit(
                    title=title,
                    url=url,
                    snippet=_plain_text(snippet_source, maximum=4_000),
                )
            )
            if len(hits) >= max_results:
                break
        return WebSearchResult(query=query, results=hits)


def _plain_text(value: object, *, maximum: int) -> str:
    text = html.unescape(_HTML_TAG.sub(" ", value if isinstance(value, str) else ""))
    return " ".join(text.split())[:maximum]
