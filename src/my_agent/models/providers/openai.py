"""OpenAI Responses API 格式转换 adapter.

该文件是允许依赖 OpenAI SDK 的基础设施边界. AgentLoop 只接触 ModelRequest 和
ModelResponse, 因此更换 Provider 不会改变核心状态机.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PIL import UnidentifiedImageError

from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import (
    ModelInputItem,
    ModelProviderCapabilities,
    ModelRequest,
    ModelResponse,
    ModelStreamEvent,
    TokenUsage,
    ToolCall,
)
from my_agent.models.errors import ModelResponseIncompleteError
from my_agent.models.image_preparation import DEFAULT_IMAGE_MAX_DIMENSION, prepare_image
from my_agent.models.lazy_client import LazyClient
from my_agent.models.stream_activity import record_response_frame
from my_agent.models.tool_arguments import decode_tool_arguments
from my_agent.observability.api_capture import ApiCaptureStore
from my_agent.observability.http_capture import capture_async_client

if TYPE_CHECKING:
    from openai import AsyncOpenAI
    from openai.types.responses import ResponseInputParam


class OpenAIResponsesProvider:
    """把统一领域对象转换成 OpenAI Responses API 请求和响应.

    adapter 刻意使用 `store=False`. 本地事件保持唯一事实源, OpenAI 类型不离开本模块.
    `provider_name` 允许 DeepSeek 等兼容服务复用格式转换, 同时保留正确的事件标识.
    """

    def __init__(
        self,
        client: AsyncOpenAI | None = None,
        *,
        provider_name: str = "openai",
        api_key: str | None = None,
        api_capture: ApiCaptureStore | None = None,
        base_url: str | None = None,
        model_aliases: dict[str, str] | None = None,
        max_retries: int | None = None,
        image_max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
    ) -> None:
        def create_client() -> AsyncOpenAI:
            from openai import AsyncOpenAI

            options: dict[str, Any] = {}
            if max_retries is not None:
                options["max_retries"] = max_retries
            return AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                **options,
                http_client=(
                    capture_async_client(
                        api_capture, provider=provider_name, timeout=600, follow_redirects=True
                    )
                    if api_capture is not None
                    else None
                ),
            )

        self._client = (
            client if client is not None else cast("AsyncOpenAI", LazyClient(create_client))
        )
        self._provider_name = provider_name
        self._model_aliases = dict(model_aliases or {})
        if image_max_dimension < 1:
            raise ValueError("Image max dimension must be positive.")
        self._image_max_dimension = image_max_dimension

    @property
    def name(self) -> str:
        return self._provider_name

    @property
    def capabilities(self) -> ModelProviderCapabilities:
        return ModelProviderCapabilities(streaming=True, tool_calling=True, reasoning_effort=True)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        """发起一次模型调用, 将输出归一化为文本、ToolCall 和 TokenUsage."""

        arguments = await self._prepare_request_arguments(request)
        response = cast(Any, await self._client.responses.create(**arguments))
        return self._normalize(response)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        """把 SDK 推理/文本 delta 和最终 Response 转成稳定领域事件."""

        terminal_response: Any = None
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        arguments = await self._prepare_request_arguments(request)
        async with self._client.responses.stream(**arguments) as stream:
            async for event in stream:
                event_type = getattr(event, "type", None)
                # Observe SDK frames, retaining only fixed categories and timings.
                # Never log model text or SDK payloads.
                delta = getattr(event, "delta", "")
                record_response_frame(event_type, delta)
                if event_type == "response.incomplete":
                    terminal_response = getattr(event, "response", None)
                    break
                if event_type == "response.failed":
                    terminal = getattr(event, "response", None)
                    error = getattr(terminal, "error", None)
                    message = getattr(error, "message", None) or "unknown provider error"
                    raise RuntimeError(f"Model response failed: {message}")
                if not delta:
                    continue
                if event_type in {
                    "response.reasoning_text.delta",
                    "response.reasoning_summary_text.delta",
                }:
                    reasoning_parts.append(str(delta))
                    yield ModelStreamEvent.reasoning_delta(str(delta))
                elif event_type == "response.output_text.delta":
                    text_parts.append(str(delta))
                    yield ModelStreamEvent.text_delta(str(delta))
            response = terminal_response or cast(Any, await stream.get_final_response())
        normalized = self._normalize(response)
        # Some compatible endpoints omit terminal content but send all its deltas.
        normalized = normalized.model_copy(
            update={
                "final_text": normalized.final_text or "".join(text_parts) or None,
                "reasoning": normalized.reasoning or "".join(reasoning_parts) or None,
            }
        )
        yield ModelStreamEvent.completed(normalized)

    async def _prepare_request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        # Pillow/file IO must not block the caller's deadline/cancellation guard.
        return await asyncio.to_thread(self._request_arguments, request)

    def _request_arguments(self, request: ModelRequest) -> dict[str, Any]:
        """构造 Responses API 参数, 流式和非流式路径保持完全一致."""

        # Responses API 接受 message、function_call 和 function_call_output 的混合输入.
        arguments: dict[str, Any] = {
            "model": self._model_aliases.get(request.model, request.model),
            "instructions": request.instructions,
            "input": cast(
                "ResponseInputParam",
                [
                    self._to_openai_item(item, image_max_dimension=self._image_max_dimension)
                    for item in request.items
                ],
            ),
            "tools": [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                    "strict": False,
                }
                for tool in request.tools
            ],
            # Runtime 会逐个完成参数/Policy 检查; 只并行执行 R0 无副作用调用。
            "parallel_tool_calls": True,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
        }
        if request.reasoning_effort is not None:
            arguments["reasoning"] = {"effort": request.reasoning_effort}
        if request.tool_choice == "none":
            arguments["tool_choice"] = "none"
        elif request.tool_choice == "required":
            arguments["tool_choice"] = "required"
        if request.output_format == "json_object":
            # Responses API 通过 text.format 启用 JSON mode; 核心请求不暴露 SDK 类型。
            arguments["text"] = {"format": {"type": "json_object"}}
        return arguments

    def _normalize(self, response: Any) -> ModelResponse:
        """从最终 SDK Response 提取领域结果."""

        output_limit = False
        if getattr(response, "status", None) == "incomplete":
            details = getattr(response, "incomplete_details", None)
            reason = getattr(details, "reason", None) or "unknown reason"
            if reason != "max_output_tokens":
                raise ModelResponseIncompleteError(str(reason))
            output_limit = True
        if getattr(response, "status", None) == "failed":
            error = getattr(response, "error", None)
            message = getattr(error, "message", None) or "unknown provider error"
            raise RuntimeError(f"Model response failed: {message}")

        # model_dump 只在 adapter 内使用. 下面提取完字段后不再向外传播厂商对象.
        raw = cast(dict[str, Any], response.model_dump())
        calls: list[ToolCall] = []
        reasoning_parts: list[str] = []
        reasoning_id: str | None = None
        truncated_calls = False
        for item in raw.get("output", []):
            item_type = item.get("type")
            if item_type == "reasoning":
                if reasoning_id is None:
                    raw_id = item.get("id")
                    if isinstance(raw_id, str) and raw_id:
                        reasoning_id = raw_id
                reasoning_parts.extend(_reasoning_texts(item))
                continue
            if item_type != "function_call":
                continue
            if output_limit:
                # Even syntactically valid arguments may be semantically incomplete.
                truncated_calls = True
                continue
            arguments = item.get("arguments", "{}")
            calls.append(
                ToolCall(
                    call_id=item.get("call_id") or item.get("id") or "unknown-call",
                    name=item["name"],
                    arguments=decode_tool_arguments(arguments),
                )
            )

        usage = cast(dict[str, int], raw.get("usage") or {})
        return ModelResponse(
            response_id=raw.get("id"),
            stop_reason="output_limit" if output_limit else "stop",
            final_text=getattr(response, "output_text", None) or _output_texts(raw) or None,
            reasoning="".join(reasoning_parts) or None,
            reasoning_id=reasoning_id,
            tool_calls=calls,
            usage=TokenUsage(
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            ),
            provider_metadata={
                "provider": self.name,
                **({"truncated_tool_calls": True} if truncated_calls else {}),
            },
        )

    @staticmethod
    def _to_openai_item(
        item: ModelInputItem,
        *,
        image_max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
    ) -> dict[str, Any]:
        """把领域历史项转换为 Responses API input item."""

        if item.kind == "message":
            return {"role": item.role, "content": item.content or ""}
        if item.kind == "reasoning":
            payload: dict[str, Any] = {
                "type": "reasoning",
                "content": [{"type": "reasoning_text", "text": item.content or ""}],
                # OpenAI 的 reasoning input item 要求 summary 字段; DeepSeek 的无状态
                # Responses API 接受同一兼容形状, 并使用 content 续接思考过程。
                "summary": [],
            }
            if item.item_id:
                payload["id"] = item.item_id
            return payload
        if item.kind == "tool_call":
            # 重新发送 tool_call 语义, 使恢复后的 run 不依赖 previous_response_id.
            return {
                "type": "function_call",
                "call_id": item.call_id,
                "name": item.name,
                "arguments": json.dumps(item.arguments or {}, ensure_ascii=False),
            }
        if image_output := tool_result_image_parts(item, max_dimension=image_max_dimension):
            return {
                "type": "function_call_output",
                "call_id": item.call_id,
                "output": image_output,
            }
        # tool_result 必须携带同一个 call_id, 模型才能关联原始调用.
        return {
            "type": "function_call_output",
            "call_id": item.call_id,
            "output": item.content or "",
        }


def tool_result_image_parts(
    item: ModelInputItem,
    *,
    max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
) -> list[dict[str, Any]] | None:
    """Materialize verified local images for either Responses or Chat Completions."""
    if item.kind != "tool_result" or item.is_error:
        return None
    if item.name == "read_document":
        return _document_output(item.content or "", max_dimension=max_dimension)
    if item.name in {"view_image", "view_pdf_page"}:
        return _view_image_output(
            item.content or "", tool_name=item.name, max_dimension=max_dimension
        )
    return None


def _document_output(
    content: str,
    *,
    max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
) -> list[dict[str, Any]]:
    """Keep textual evidence and materialize bounded, hash-checked source pages."""
    try:
        parsed: object = decode_tool_result(content)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        return [
            {
                "type": "input_text",
                "text": (
                    "Visual verification incomplete: invalid document result. "
                    "Read the document again."
                ),
            }
        ]
    result = cast(dict[str, Any], parsed)
    pages = result.get("document_images")
    output: list[dict[str, Any]] = [{"type": "input_text", "text": content}]
    if not isinstance(pages, list) or not 1 <= len(cast(list[object], pages)) <= 3:
        output.append(
            {
                "type": "input_text",
                "text": (
                    "Visual verification incomplete: page images missing or omitted. "
                    "Use read_document again for the relevant pages; do not rely on text alone."
                ),
            }
        )
        return output
    page_items = cast(list[object], pages)
    attached = 0
    for page in page_items:
        if not isinstance(page, dict):
            continue
        payload = {**cast(dict[str, Any], page), "path": result.get("path")}
        rendered = (
            _view_image_output(
                json.dumps(payload), tool_name="view_pdf_page", max_dimension=max_dimension
            )
            or []
        )
        attached += sum(part.get("type") == "input_image" for part in rendered)
        output.extend(rendered)
    output.append(
        {
            "type": "input_text",
            "text": (
                f"Document pixel inputs attached: {attached}/{len(page_items)}. "
                + (
                    "Inspect these images before relying on extracted content; rendering alone "
                    "does not verify a transcription."
                    if attached == len(page_items)
                    else "Visual verification incomplete: a page image is unavailable or changed. "
                    "Read the document again; do not present text-only findings as verified."
                )
            ),
        }
    )
    return output


def _view_image_output(
    content: str,
    *,
    tool_name: str = "view_image",
    max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
) -> list[dict[str, Any]] | None:
    """Materialize a validated image only at the provider boundary, never in events."""

    region: dict[str, object] | None = None
    selected_region: tuple[int, int, int, int] | None = None
    try:
        parsed: object = decode_tool_result(content)
        if not isinstance(parsed, dict):
            return None
        result = cast(dict[str, object], parsed)
        image_value = result.get("image_input")
        if not isinstance(image_value, dict):
            return None
        image = cast(dict[str, Any], image_value)
        path = Path(str(image["source_path"]))
        media_type = str(image["media_type"])
        expected_hash = str(image["sha256"])
        expected_size = int(image["total_bytes"])
        if not path.is_absolute() or media_type not in {"image/png", "image/jpeg", "image/webp"}:
            raise ValueError("Invalid image reference.")
        with path.open("rb") as stream:
            raw = stream.read(10 * 1024 * 1024 + 1)
        if (
            not raw
            or len(raw) > 10 * 1024 * 1024
            or len(raw) != expected_size
            or hashlib.sha256(raw).hexdigest() != expected_hash
        ):
            raise ValueError("Image changed since view_image; call the tool again.")
        raw_region: object = image.get("region")
        if raw_region is not None:
            if not isinstance(raw_region, dict):
                raise ValueError("Invalid image region.")
            region = cast(dict[str, object], raw_region)
            coordinates = [region.get(key) for key in ("x", "y", "width", "height")]
            if any(not isinstance(value, int) or isinstance(value, bool) for value in coordinates):
                raise ValueError("Invalid image region.")
            x, y, width, height = cast(list[int], coordinates)
            if x < 0 or y < 0 or width < 1 or height < 1:
                raise ValueError("Invalid image region.")
            selected_region = (x, y, width, height)
        prepared = prepare_image(
            raw,
            media_type,
            int(image["width"]),
            int(image["height"]),
            selected_region,
            max_dimension=max_dimension,
        )
        raw, media_type = prepared.data, prepared.media_type
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError, UnidentifiedImageError):
        return [
            {
                "type": "input_text",
                "text": f"Image unavailable or changed; call {tool_name} again.",
            }
        ]
    dimensions = f"{int(image['width'])} x {int(image['height'])} pixels"
    region_description = (
        f" Crop: x={region['x']}, y={region['y']}, "
        f"width={region['width']}, height={region['height']}."
        if region is not None
        else ""
    )
    if tool_name == "view_pdf_page":
        source_description = (
            f"PDF page {result.get('page')} from {result.get('path')} is attached below. "
            f"For small details, call view_image on {result.get('rendered_path')} with a "
            "bounded pixel region."
        )
    else:
        source_description = (
            "The image opened by view_image is attached below. "
            "For small details, call view_image again with a bounded pixel region."
        )
    return [
        {
            "type": "input_text",
            "text": (
                f"{source_description} Original dimensions: {dimensions}.{region_description} "
                f"Source file: {result.get('rendered_path') or result.get('path') or path}. "
                f"{prepared.note}"
            ),
        },
        {
            "type": "input_image",
            "image_url": f"data:{media_type};base64,{base64.b64encode(raw).decode('ascii')}",
            "detail": "high",
        },
    ]


def _reasoning_texts(item: dict[str, Any]) -> list[str]:
    # Ark-compatible responses may put the provider-reported plaintext in summary
    # rather than content. Preserve that text, without duplicating both shapes or
    # pretending to recover any hidden reasoning the provider never returned.
    for field in ("content", "summary"):
        parts: list[str] = []
        raw_content: object = item.get(field)
        content = cast(list[object], raw_content) if isinstance(raw_content, list) else []
        for raw_part in content:
            if not isinstance(raw_part, dict):
                continue
            part = cast(dict[str, Any], raw_part)
            if part.get("type") in {"reasoning_text", "summary_text"} and part.get("text"):
                parts.append(str(part["text"]))
        if parts:
            return parts
    return []


def _output_texts(response: dict[str, Any]) -> str:
    """Read message text when a compatible SDK has no output_text convenience property."""

    parts: list[str] = []
    raw_output: object = response.get("output")
    output = cast(list[object], raw_output) if isinstance(raw_output, list) else []
    for raw_item in output:
        if not isinstance(raw_item, dict):
            continue
        item = cast(dict[str, Any], raw_item)
        if item.get("type") != "message":
            continue
        raw_content: object = item.get("content")
        content_items = cast(list[object], raw_content) if isinstance(raw_content, list) else []
        for raw_content_item in content_items:
            if isinstance(raw_content_item, dict):
                content = cast(dict[str, Any], raw_content_item)
                if content.get("type") != "output_text":
                    continue
                text: object = content.get("text")
                if isinstance(text, str):
                    parts.append(text)
    return "".join(parts)
