"""Keyless Bing search through DDGS, behind the project's WebSearchClient port."""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Callable
from importlib import import_module
from typing import Any, Protocol, cast

from my_agent.tools.external_protocol import WebSearchHit, WebSearchResult
from my_agent.tools.network import validate_http_url, validate_network_target

_BING_SEARCH_URL = "https://www.bing.com/search"
_HTML_TAG = re.compile(r"<[^>]+>")


class _DdgsClient(Protocol):
    def text(
        self, query: str, *, region: str, backend: str, max_results: int
    ) -> list[dict[str, Any]]: ...


class DdgsBingSearchClient:
    """Search Bing's public results through DDGS; this is not Microsoft's retired API."""

    def __init__(
        self,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
    ) -> None:
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains

    async def search(
        self,
        query: str,
        *,
        max_results: int,
        language: str | None,
        timeout_seconds: float,
    ) -> WebSearchResult:
        await validate_network_target(
            _BING_SEARCH_URL,
            allow_private_networks=self._allow_private_networks,
            allowed_domains=self._allowed_domains,
        )
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(
                    _search_sync, query, max_results, _region(language), timeout_seconds
                ),
                timeout=timeout_seconds,
            )
        except TimeoutError as error:
            raise TimeoutError("DDGS Bing search exceeded its time limit.") from error
        except Exception as error:
            raise RuntimeError(f"DDGS Bing search failed ({type(error).__name__}).") from error

        hits: list[WebSearchHit] = []
        for raw_item in raw:
            if not isinstance(raw_item, dict):
                continue
            item = cast(dict[str, Any], raw_item)
            url = str(item.get("href", "")).strip()
            try:
                validate_http_url(url)
            except ValueError:
                continue
            title = _plain_text(item.get("title"), maximum=500) or url[:500]
            hits.append(
                WebSearchHit(
                    title=title,
                    url=url,
                    snippet=_plain_text(item.get("body"), maximum=4_000),
                )
            )
            if len(hits) >= max_results:
                break
        return WebSearchResult(query=query, results=hits)


def _search_sync(query: str, max_results: int, region: str, timeout_seconds: float) -> list[Any]:
    ddgs_factory = cast(Callable[..., _DdgsClient], import_module("ddgs").DDGS)
    return ddgs_factory(timeout=timeout_seconds).text(
        query, region=region, backend="bing", max_results=max_results
    )


def _region(language: str | None) -> str:
    if not language:
        return "us-en"
    parts = language.lower().split("-")
    if len(parts) == 2:
        return f"{parts[1]}-{parts[0]}"
    return {"en": "us-en", "zh": "cn-zh"}.get(parts[0], f"{parts[0]}-{parts[0]}")


def _plain_text(value: object, *, maximum: int) -> str:
    text = html.unescape(_HTML_TAG.sub(" ", str(value or "")))
    return " ".join(text.split())[:maximum]
