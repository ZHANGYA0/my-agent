"""SearXNG JSON Search API adapter。"""

from __future__ import annotations

import html
import json
import re
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.external_protocol import WebSearchHit, WebSearchResult
from my_agent.tools.network import validate_http_url

_HTML_TAG = re.compile(r"<[^>]+>")


class SearxngSearchClient:
    """调用用户配置的 SearXNG `/search?format=json` endpoint。"""

    def __init__(
        self,
        endpoint: str,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        validate_http_url(endpoint)
        self._endpoint = endpoint
        self._web = HttpxWebClient(
            allow_private_networks=allow_private_networks,
            allowed_domains=allowed_domains,
            transport=transport,
        )

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        language: str | None,
        timeout_seconds: float,
    ) -> WebSearchResult:
        response = await self._web.fetch(
            _search_url(self._endpoint, query, language),
            timeout_seconds=timeout_seconds,
            max_bytes=1_000_000,
        )
        if response.status_code != 200:
            raise RuntimeError(f"Search endpoint returned HTTP {response.status_code}.")
        try:
            payload: Any = json.loads(response.body)
        except json.JSONDecodeError as error:
            raise RuntimeError("Search endpoint did not return valid JSON.") from error
        document = cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
        raw_results = document.get("results")
        if not isinstance(raw_results, list):
            raise RuntimeError("Search response has no results list.")
        hits: list[WebSearchHit] = []
        for raw_item in cast(list[Any], raw_results):
            if not isinstance(raw_item, dict):
                continue
            item = cast(dict[str, Any], raw_item)
            title = _plain_text(item.get("title"), maximum=500)
            url = str(item.get("url", "")).strip()
            snippet = _plain_text(item.get("content"), maximum=4_000)
            try:
                validate_http_url(url)
            except ValueError:
                continue
            if not title:
                title = url
            hits.append(WebSearchHit(title=title, url=url, snippet=snippet))
            if len(hits) >= max_results:
                break
        return WebSearchResult(query=query, results=hits)


def _search_url(endpoint: str, query: str, language: str | None) -> str:
    parsed = urlsplit(endpoint)
    parameters = dict(parse_qsl(parsed.query, keep_blank_values=True))
    parameters.update({"q": query, "format": "json", "categories": "general"})
    if language:
        parameters["language"] = language
    return urlunsplit(parsed._replace(query=urlencode(parameters)))


def _plain_text(value: object, *, maximum: int) -> str:
    text = html.unescape(_HTML_TAG.sub(" ", str(value or "")))
    return " ".join(text.split())[:maximum]
