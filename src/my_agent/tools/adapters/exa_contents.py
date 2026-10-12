"""Known-URL content extraction through Exa's /contents API."""

from __future__ import annotations

import ipaddress
import json
from typing import Any, cast

import httpx

from my_agent.tools.failures import PublicToolError, ToolFailureCode, http_failure
from my_agent.tools.network import domain_is_allowed, validate_http_url, validate_network_target

EXA_CONTENTS_URL = "https://api.exa.ai/contents"
# This is a transport/memory bound, not the model's context allowance. Full
# documents are paginated by ExaContentsTool before the executor stores/previews
# each page. A search-sized 1 MB cap rejected books before that paging could run.
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# Explicit product transport budget. Exa has no arbitrary text-offset option:
# the tool pages this bounded extraction, not an unbounded remote document.
_MAX_TEXT_CHARACTERS = 1_000_000


class ExaContentsClient:
    """Read public URLs via Exa when direct retrieval is unavailable or unsuitable."""

    def __init__(
        self,
        api_key: str,
        *,
        allowed_domains: tuple[str, ...] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Exa contents requires an API key.")
        self._api_key = api_key
        self._allowed_domains = allowed_domains
        self._transport = transport

    async def extract(
        self, url: str, *, mode: str, timeout_seconds: float, include_images: bool = False
    ) -> dict[str, Any]:
        host, _ = validate_http_url(url)
        if not domain_is_allowed(host, self._allowed_domains):
            raise PermissionError(f"Web target domain {host!r} is not allowlisted.")
        if host.casefold().rstrip(".") == "localhost" or host.casefold().endswith(".local"):
            raise PermissionError("Local targets are not available through Exa contents.")
        try:
            if not ipaddress.ip_address(host).is_global:
                raise PermissionError(
                    "Non-public IP targets are not available through Exa contents."
                )
        except ValueError:
            pass
        if mode not in {"highlights", "text"}:
            raise ValueError("Exa contents mode must be highlights or text.")
        request: dict[str, Any] = {
            "urls": [url],
            mode: {"maxCharacters": _MAX_TEXT_CHARACTERS} if mode == "text" else True,
        }
        if include_images:
            request["extras"] = {"richImageLinks": 40}
        # Exa retrieves the page from its own network. Validate the API endpoint's
        # DNS, but do not conflate this host's DNS overrides with the remote URL.
        await validate_network_target(
            EXA_CONTENTS_URL,
            allow_private_networks=False,
            allowed_domains=self._allowed_domains,
        )
        try:
            async with httpx.AsyncClient(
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
                    if response.status_code != 200:
                        raise http_failure(response.status_code)
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise PublicToolError(ToolFailureCode.RESPONSE_TOO_LARGE)
                        raw.extend(chunk)
        except httpx.TimeoutException as error:
            raise TimeoutError("Exa contents exceeded its time limit.") from error
        except httpx.RequestError:
            raise PublicToolError(ToolFailureCode.CONNECTION_FAILED) from None
        try:
            parsed: Any = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE) from error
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
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE)
        if matching_status.get("status") != "success":
            raise PublicToolError(ToolFailureCode.EXTRACTION_UNAVAILABLE)
        raw_results: object = document.get("results")
        if not isinstance(raw_results, list):
            raise PublicToolError(ToolFailureCode.INVALID_RESPONSE)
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
                raise PublicToolError(ToolFailureCode.EXTRACTION_UNAVAILABLE)
            image_links: list[dict[str, str]] = []
            extras: object = item.get("extras")
            images: object = (
                cast(dict[str, object], extras).get("richImageLinks")
                if isinstance(extras, dict) else None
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
                    image_links.append({
                        "url": image_url, "alt": alt[:500] if isinstance(alt, str) else ""
                    })
            return {
                "url": url,
                "mode": mode,
                "content": content,
                "source": str(matching_status.get("source", "unknown")),
                "image_links": image_links,
                "extraction_limit_characters": _MAX_TEXT_CHARACTERS if mode == "text" else None,
                "extraction_may_be_truncated": (
                    mode == "text" and len(content) >= _MAX_TEXT_CHARACTERS
                ),
            }
        raise PublicToolError(ToolFailureCode.INVALID_RESPONSE)
