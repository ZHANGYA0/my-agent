"""Known-URL content extraction through Exa's /contents API."""

from __future__ import annotations

import ipaddress
import json
from typing import Any, cast
from urllib.parse import urljoin

import httpx

from my_agent.observability.http_capture import capture_async_client
from my_agent.tools.failures import (
    PublicHttpToolError,
    PublicNetworkPermissionError,
    PublicToolError,
    ToolFailureCode,
    external_error_evidence,
    http_failure,
)
from my_agent.tools.network import (
    domain_is_allowed,
    network_target_diagnostics,
    validate_http_url,
    validate_network_target,
)
from my_agent.tools.retrieval_feedback import (
    PublicRetrievalError,
    RetrievalService,
    RetrievalStage,
    retrieval_transport_error,
)

EXA_CONTENTS_URL = "https://api.exa.ai/contents"
# Exceptional transport/memory guard, unrelated to model context. Preserve the
# complete returned extraction; the executor stores it before paging its display.
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024


class ExaContentsClient:
    """Read public URLs via Exa when direct retrieval is unavailable or unsuitable."""

    def __init__(
        self,
        api_key: str,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Exa contents requires an API key.")
        self._api_key = api_key
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains
        self._transport = transport

    async def extract(
        self,
        url: str,
        *,
        mode: str,
        timeout_seconds: float,
        include_images: bool = False,
        include_links: bool = False,
        max_age_hours: int | None = None,
    ) -> dict[str, Any]:
        host, _ = validate_http_url(url)
        if not domain_is_allowed(host, self._allowed_domains):
            raise PublicNetworkPermissionError(
                ToolFailureCode.NETWORK_DOMAIN_DENIED,
                {
                    **network_target_diagnostics(url),
                    "stage": "local_network_policy",
                    "rule": "network_allowed_domains",
                    "allowed_domains": list(self._allowed_domains),
                },
            )
        normalized_host = host.casefold().rstrip(".")
        local_target = normalized_host == "localhost" or normalized_host.endswith(".local")
        try:
            local_target |= not ipaddress.ip_address(host).is_global
        except ValueError:
            pass
        if not self._allow_private_networks and local_target:
            raise PublicNetworkPermissionError(
                ToolFailureCode.NETWORK_ADDRESS_DENIED,
                {
                    **network_target_diagnostics(url),
                    "stage": "local_network_policy",
                    "rule": "allow_private_network_tools=false",
                    "resolved_addresses": [],
                    "reason": "The Exa source URL is a local hostname or non-public literal IP.",
                },
            )
        if mode not in {"highlights", "text"}:
            raise ValueError("Exa contents mode must be highlights or text.")
        request: dict[str, Any] = {
            "urls": [url],
            mode: True,
        }
        if max_age_hours is not None:
            if type(max_age_hours) is not int or not -1 <= max_age_hours <= 720:
                raise ValueError("max_age_hours must be an integer between -1 and 720.")
            request["maxAgeHours"] = max_age_hours
            if max_age_hours >= 0:
                request["livecrawlTimeout"] = max(1, min(15000, int(timeout_seconds * 1000)))
        if include_images:
            request["extras"] = {"richImageLinks": 40}
        if include_links:
            request.setdefault("extras", {})["links"] = 40
        # Exa retrieves the page from its own network. Validate the API endpoint's
        # DNS, but do not conflate this host's DNS overrides with the remote URL.
        await validate_network_target(
            EXA_CONTENTS_URL,
            allow_private_networks=self._allow_private_networks,
            allowed_domains=self._allowed_domains,
        )
        try:
            async with capture_async_client(
                provider="exa-contents",
                transport=self._transport,
                follow_redirects=False,
                timeout=timeout_seconds,
                trust_env=False,
            ) as client:
                async with client.stream(
                    "POST",
                    EXA_CONTENTS_URL,
                    headers={"x-api-key": self._api_key},
                    json=request,
                ) as response:
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise PublicToolError(ToolFailureCode.RESPONSE_TOO_LARGE)
                        raw.extend(chunk)
                    response_body = raw.decode(response.encoding or "utf-8", errors="replace")
                    response_content_type = response.headers.get("content-type", "")
                    if response.status_code != 200:
                        raise http_failure(
                            response.status_code,
                            body=response_body,
                            content_type=response_content_type,
                            allow_source_details=True,
                            secret_values=(self._api_key,),
                        )
        except httpx.RequestError as error:
            raise retrieval_transport_error(RetrievalService.EXA, error) from None

        def invalid_response() -> PublicToolError:
            return PublicHttpToolError(
                ToolFailureCode.INVALID_RESPONSE,
                200,
                external_error_evidence(
                    response_body,
                    content_type=response_content_type,
                    secret_values=(self._api_key,),
                ),
            )

        try:
            parsed: Any = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise invalid_response() from error
        document = cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}
        raw_statuses: object = document.get("statuses")
        status_items = cast(list[object], raw_statuses) if isinstance(raw_statuses, list) else []
        matching_status: dict[str, Any] | None = None
        for raw_status in status_items:
            if not isinstance(raw_status, dict):
                continue
            status = cast(dict[str, Any], raw_status)
            if status.get("id") == url:
                matching_status = status
                break
        if matching_status is None:
            raise invalid_response()
        if matching_status.get("status") != "success":
            raw_error = matching_status.get("error")
            details = cast(dict[str, Any], raw_error) if isinstance(raw_error, dict) else {}
            raise PublicRetrievalError(
                RetrievalService.EXA,
                RetrievalStage.EXTRACTION,
                tag=details.get("tag"),
                provider_status=details.get("httpStatusCode"),
                evidence=external_error_evidence(
                    response_body,
                    content_type=response_content_type,
                    secret_values=(self._api_key,),
                ),
            )
        raw_results: object = document.get("results")
        if not isinstance(raw_results, list):
            raise invalid_response()
        for raw_item in cast(list[object], raw_results):
            if not isinstance(raw_item, dict):
                continue
            item = cast(dict[str, Any], raw_item)
            if item.get("url") != url:
                continue
            content: object = item.get("text") if mode == "text" else item.get("highlights")
            if isinstance(content, list):
                content = "\n".join(
                    part for part in cast(list[object], content) if isinstance(part, str)
                )
            if not isinstance(content, str):
                raise invalid_response()
            image_links: list[dict[str, str]] = []
            extras: object = item.get("extras")
            page_links: list[str] = []
            raw_links = (
                cast(dict[str, object], extras).get("links") if isinstance(extras, dict) else None
            )
            if include_links and isinstance(raw_links, list):
                for link in cast(list[object], raw_links)[:40]:
                    if not isinstance(link, str) or not link or len(link) > 4_096:
                        continue
                    # Preserve source-relative hrefs; do not guess an archive's original base.
                    try:
                        validate_http_url(urljoin(url, link))
                    except (ValueError, PermissionError):
                        continue
                    page_links.append(link)
            images: object = (
                cast(dict[str, object], extras).get("richImageLinks")
                if isinstance(extras, dict)
                else None
            )
            if include_images and isinstance(images, list):
                for raw_image in cast(list[object], images)[:40]:
                    if not isinstance(raw_image, dict):
                        continue
                    image = cast(dict[str, object], raw_image)
                    image_url = image.get("url")
                    if not isinstance(image_url, str) or len(image_url) > 4_096:
                        continue
                    try:
                        validate_http_url(image_url)
                    except (ValueError, PermissionError):
                        continue
                    alt = image.get("alt", "")
                    image_links.append(
                        {"url": image_url, "alt": alt[:500] if isinstance(alt, str) else ""}
                    )
            return {
                "url": url,
                "mode": mode,
                "content": content,
                "source": str(matching_status.get("source", "unknown")),
                "image_links": image_links,
                "page_links": page_links,
                # No local/request character limit. Exa's own extraction coverage
                # is unknown; a short successful response is not proof of EOF.
                "extraction_limit_characters": None,
                "extraction_may_be_truncated": True,
            }
        raise invalid_response()
