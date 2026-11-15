"""Public historical Web search through Arquivo.pt."""

from __future__ import annotations

import html
import json
import re
from calendar import monthrange
from datetime import date
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx

from my_agent.observability.http_capture import capture_async_client
from my_agent.tools.external_protocol import WebArchiveHit, WebArchiveSearchResult
from my_agent.tools.failures import PublicToolError, ToolFailureCode, http_failure
from my_agent.tools.network import validate_http_url, validate_network_target
from my_agent.tools.retrieval_feedback import RetrievalService, retrieval_transport_error

ARQUIVO_SEARCH_URL = "https://arquivo.pt/textsearch"
_MAX_RESPONSE_BYTES = 1_000_000
_HTML_TAG = re.compile(r"<[^>]+>")


class ArquivoSearchClient:
    """Search timestamped public captures without hiding archive provenance."""

    def __init__(
        self,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains
        self._transport = transport

    async def search(
        self,
        query: str,
        *,
        site: str | None,
        from_date: str | None,
        to_date: str | None,
        max_results: int,
        timeout_seconds: float,
        url: str | None = None,
        offset: int = 0,
    ) -> WebArchiveSearchResult:
        if url:
            validate_http_url(url)
            if query:
                raise ValueError("Use either an archive text query or an exact original URL.")
        elif not query.strip() or query.strip().startswith(("http://", "https://")):
            raise ValueError("Use url for an original URL, or query for search terms.")
        if not 0 <= offset <= 10_000:
            raise ValueError("Archive offset must be between 0 and 10000.")
        lower = _normalize_date(from_date, end=False) if from_date else None
        upper = _normalize_date(to_date, end=True) if to_date else None
        if lower and upper and lower > upper:
            raise ValueError("Archive from_date must not be after to_date.")
        await validate_network_target(
            ARQUIVO_SEARCH_URL,
            allow_private_networks=self._allow_private_networks,
            allowed_domains=self._allowed_domains,
        )
        params: dict[str, str | int] = {
            "maxItems": max_results,
            "offset": offset,
        }
        params["versionHistory" if url else "q"] = url or query
        if site:
            params["siteSearch"] = _normalize_site(site)
        if lower:
            params["from"] = lower
        if upper:
            params["to"] = upper
        try:
            async with capture_async_client(
                provider="arquivo-search",
                transport=self._transport,
                follow_redirects=False,
                timeout=timeout_seconds,
                trust_env=False,
            ) as client:
                async with client.stream("GET", ARQUIVO_SEARCH_URL, params=params) as response:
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
                        )
        except httpx.RequestError as error:
            raise retrieval_transport_error(RetrievalService.ARQUIVO, error) from None

        try:
            payload: Any = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE) from error
        document = cast(dict[str, Any], payload) if isinstance(payload, dict) else {}
        raw_results = document.get("response_items")
        if not isinstance(raw_results, list):
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE)
        hits: list[WebArchiveHit] = []
        for raw_item in cast(list[Any], raw_results):
            if not isinstance(raw_item, dict):
                continue
            item = cast(dict[str, Any], raw_item)
            original_url = item.get("originalURL")
            archive_url = (
                item.get("linkToNoFrame")
                or item.get("linkToOriginalFile")
                or item.get("linkToArchive")
            )
            captured_at = item.get("tstamp")
            if not all(
                isinstance(value, str) for value in (original_url, archive_url, captured_at)
            ):
                continue
            try:
                validate_http_url(cast(str, original_url))
                validate_http_url(cast(str, archive_url))
            except ValueError:
                continue
            timestamp = cast(str, captured_at)
            if re.fullmatch(r"\d{14}", timestamp) is None:
                continue
            if (lower and timestamp < lower) or (upper and timestamp > upper):
                continue
            raw_text_url = item.get("linkToExtractedText")
            text_url = raw_text_url if isinstance(raw_text_url, str) else None
            if text_url is not None:
                try:
                    validate_http_url(text_url)
                except ValueError:
                    text_url = None
            title = _plain_text(item.get("title"), maximum=500) or cast(str, original_url)[:500]
            raw_status = item.get("statusCode")
            archived_status = (
                raw_status if type(raw_status) is int and 100 <= raw_status <= 599 else None
            )
            hits.append(
                WebArchiveHit(
                    title=title,
                    original_url=cast(str, original_url),
                    archive_url=cast(str, archive_url),
                    text_url=text_url,
                    captured_at=timestamp,
                    archived_http_status=archived_status,
                    snippet=_plain_text(item.get("snippet"), maximum=4_000),
                )
            )
            if len(hits) >= max_results:
                break
        raw_total = document.get("estimated_nr_results", document.get("total_items"))
        estimated_total = int(str(raw_total)) if re.fullmatch(r"\d{1,12}", str(raw_total)) else None
        next_offset = None
        next_page = document.get("next_page")
        if isinstance(next_page, str) and raw_results:
            parsed_next = urlsplit(next_page)
            if parsed_next.hostname == "arquivo.pt" and parsed_next.path == "/textsearch":
                raw_offset = parse_qs(parsed_next.query).get("offset", [""])[0]
                if raw_offset.isdigit() and offset < int(raw_offset) <= 10_000:
                    candidate_offset = int(raw_offset)
                    if estimated_total is None or candidate_offset < estimated_total:
                        next_offset = candidate_offset
        return WebArchiveSearchResult(
            query=url or query,
            results=hits,
            next_offset=next_offset,
            estimated_total=estimated_total,
        )


def _normalize_site(site: str) -> str:
    candidate = site.strip()
    if "://" in candidate:
        host, _ = validate_http_url(candidate)
        candidate = host
    candidate = candidate.casefold().rstrip(".")
    if not candidate or "/" in candidate or " " in candidate:
        raise ValueError("Archive site must be a host name, not a URL path or search query.")
    return candidate


def _normalize_date(value: str, *, end: bool) -> str:
    candidate = value.strip()
    if re.fullmatch(r"\d{4}", candidate):
        date(int(candidate), 1, 1)
        return f"{candidate}{'1231235959' if end else '0101000000'}"
    if re.fullmatch(r"\d{4}-\d{2}", candidate):
        year, month = (int(part) for part in candidate.split("-"))
        date(year, month, 1)
        day = monthrange(year, month)[1] if end else 1
        return f"{year:04d}{month:02d}{day:02d}{'235959' if end else '000000'}"
    try:
        parsed = date.fromisoformat(candidate)
    except ValueError as error:
        raise ValueError("Archive dates must be YYYY, YYYY-MM, or YYYY-MM-DD.") from error
    suffix = "235959" if end else "000000"
    return f"{parsed:%Y%m%d}{suffix}"


def _plain_text(value: object, *, maximum: int) -> str:
    text = html.unescape(_HTML_TAG.sub(" ", value if isinstance(value, str) else ""))
    return " ".join(text.split())[:maximum]
