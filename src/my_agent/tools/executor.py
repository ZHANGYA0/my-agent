"""统一工具执行和结果序列化."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import httpx
from jsonschema.exceptions import ValidationError
from jsonschema.validators import validator_for
from pydantic import BaseModel, Field

from my_agent.artifacts.models import ArtifactLineage, StoredArtifact
from my_agent.artifacts.protocol import ArtifactBlobStore
from my_agent.context.protocol import TokenEstimator
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.models import (
    SourceReference,
    SourceReferenceKind,
    ToolCall,
    ToolIdempotency,
    ToolSpec,
)
from my_agent.tools.failures import PublicToolError, ToolFailureCode
from my_agent.tools.protocol import (
    ArgumentValidatingTool,
    BoundedResultTool,
    SourceProducingTool,
    ToolExecutionContext,
)
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import ResultView, read_page, result_fits, serialize_result
from my_agent.tools.results import ToolResultStore


class ToolExecutionError(RuntimeError):
    """屏蔽具体工具异常类型的统一执行错误."""

    def __init__(
        self,
        message: str,
        *,
        error_type: str | None = None,
        public_summary: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type or type(self).__name__
        self.public_summary = public_summary or "The tool failed during execution."


class ToolArgumentsError(ToolExecutionError):
    """Model arguments violate the public schema or pure semantic contract."""

    pass


class ToolOutputError(ToolExecutionError):
    """工具返回值不符合声明的 output Schema。"""

    pass


class ToolExecutionOutcome(BaseModel):
    """工具公开输出与同次执行捕获的 Artifact 元数据。"""

    output: str
    artifacts: list[StoredArtifact] = Field(default_factory=lambda: list[StoredArtifact]())
    artifact_capture_error_types: list[str] = Field(default_factory=lambda: list[str]())
    source_capture_error_types: list[str] = Field(default_factory=lambda: list[str]())
    sources: list[SourceReference] = Field(default_factory=lambda: list[SourceReference]())


class DefaultToolExecutor:
    """调用注册工具, 并保证返回值能进入 JSON 事件和模型上下文."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        result_store: ToolResultStore | None = None,
        artifact_store: ArtifactBlobStore | None = None,
        token_estimator: TokenEstimator | None = None,
    ) -> None:
        self._registry = registry
        self._result_store = result_store
        self._artifact_store = artifact_store
        self._token_estimator = token_estimator or HeuristicTokenEstimator()
        self._semaphores = {
            spec.name: asyncio.Semaphore(spec.max_concurrency) for spec in registry.specs()
        }

    async def execute(self, call: ToolCall, context: ToolExecutionContext) -> str:
        """执行调用并把非字符串结果序列化为 JSON."""

        return (await self.execute_with_artifacts(call, context)).output

    async def execute_with_artifacts(
        self, call: ToolCall, context: ToolExecutionContext
    ) -> ToolExecutionOutcome:
        """执行一次工具, 并把 blob 捕获结果交给 Runtime 记录事实。"""

        self.validate(call)
        tool = self._registry.get(call.name)
        spec = tool.spec
        fits = result_fits(spec.name, call.call_id, max_bytes=spec.max_result_bytes,
                           estimator=self._token_estimator)
        context = context.model_copy(update={"result_output_fits": fits})
        semaphore = self._semaphores.setdefault(spec.name, asyncio.Semaphore(spec.max_concurrency))
        result: Any = None
        async with semaphore:
            for attempt in range(1, spec.retry.max_attempts + 1):
                try:
                    async with asyncio.timeout(spec.timeout_seconds):
                        result = await tool.execute(call.arguments, context)
                    break
                except Exception as error:
                    retry_safe = (
                        not spec.has_side_effects or spec.idempotency != ToolIdempotency.NONE
                    )
                    if attempt >= spec.retry.max_attempts or not retry_safe:
                        raise ToolExecutionError(
                            f"{type(error).__name__}: {error}",
                            error_type=type(error).__name__,
                            public_summary=_public_error_summary(error),
                        ) from error
                    if spec.retry.backoff_seconds:
                        await asyncio.sleep(spec.retry.backoff_seconds * attempt)
        self._validate_output(spec, result)
        source_capture_errors: list[str] = []
        try:
            sources = (
                tool.source_references(result) if isinstance(tool, SourceProducingTool) else []
            )
        except Exception as error:
            # Source projection is auxiliary metadata. A malformed final URL or another
            # projection error must not turn an already completed tool call into a run-level
            # failure or cause the underlying action to be repeated.
            sources = []
            source_capture_errors.append(type(error).__name__)
        artifacts: list[StoredArtifact] = []
        capture_errors: list[str] = []
        typed_result = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        if (
            self._artifact_store is not None
            and "workspace:write" in spec.resource_scopes
            and isinstance(typed_result.get("path"), str)
        ):
            try:
                artifact_path = Path(str(typed_result["path"]))
                if not artifact_path.is_absolute():
                    artifact_path = context.workspace / artifact_path
                stored = await self._artifact_store.save_file(
                    context.run_id,
                    call.call_id,
                    artifact_path,
                    workspace=context.workspace,
                )
                raw_lineage = typed_result.get("derived_from", [])
                lineage = (
                    [ArtifactLineage.model_validate(item) for item in cast(list[Any], raw_lineage)]
                    if isinstance(raw_lineage, list)
                    else []
                )
                artifacts.append(stored.model_copy(update={"derived_from": lineage}))
            except Exception as error:
                # 工具副作用已经成功; Artifact 捕获失败不能诱导 Runtime 重试该副作用.
                capture_errors.append(type(error).__name__)
        serialized = serialize_result(result)
        raw = serialized.encode("utf-8")
        if isinstance(tool, BoundedResultTool) and tool.bounded_output and not fits(result):
            raise ToolOutputError("Bounded result tool exceeded its output budget; "
                                  "output was not recursively stored.")
        if fits(result):
            return ToolExecutionOutcome(
                output=serialized,
                artifacts=artifacts,
                artifact_capture_error_types=capture_errors,
                source_capture_error_types=source_capture_errors,
                sources=sources,
            )
        content_type = "text/plain" if isinstance(result, str) else "application/json"
        stored = None
        if self._result_store is not None:
            try:
                stored = await self._result_store.save_text(
                    context.run_id,
                    call.call_id,
                    serialized,
                    media_type=content_type,
                    filename=f"tool-result-{call.call_id}.txt",
                )
            except Exception as error:
                # 工具本身已经运行成功, 不能因为捕获失败而诱导重复执行其副作用。
                capture_errors.append(type(error).__name__)
        else:
            capture_errors.append("ResultStoreUnavailable")
        if stored is not None:
            artifacts.append(StoredArtifact.model_validate(stored.model_dump()))
        search_index = _search_result_index(sources, budget=min(spec.max_result_bytes // 4, 1000))
        envelope: dict[str, Any] = {
            "status": "completed", "content_type": content_type, "truncated": True,
            "result_ref": stored.ref if stored is not None else None,
            "artifact_id": stored.artifact_id if stored is not None else None,
            "total_bytes": len(raw), "sha256": stored.sha256 if stored is not None else None,
            "capture_error": capture_errors[-1] if stored is None else None,
            "recoverable": stored is not None,
            "available_operations": ["tool_result_read", "tool_result_search"] if stored else [],
            **({"search_result_index": search_index} if search_index is not None else {}),
            # Explicit viewing calls keep bounded image references, never auto-add pixels to text.
            **({key: typed_result[key] for key in (
                "path", "source_sha256", "start", "next_start", "page_count",
                "document_images", "visual_evidence",
            )} if spec.name == "read_document" else {}),
            # A screenshot path and verified media position describe the action,
            # not page HTML. Keep them visible even when HTML consumes the preview.
            # They remain part of the same final token/byte budget checked below.
            **({key: typed_result[key] for key in ("path", "media_observations")
                if key in typed_result} if spec.name == "browser_interact" else {}),
            # Local result cursors cover this captured page, not the whole remote
            # extraction. Show both continuation layers before the long content.
            **({
                **{key: typed_result[key] for key in (
                    "url", "mode", "source", "total_characters", "next_offset_chars",
                    "extraction_limit_characters", "extraction_may_be_truncated",
                    "coverage_guidance",
                ) if key in typed_result},
                "extraction_page_truncated": typed_result.get("truncated", False),
            } if spec.name == "exa_contents" else {}),
        }
        view = await asyncio.to_thread(ResultView.from_text, serialized)
        try:
            page = read_page(view, stored.ref if stored else "", fits, extra=envelope,
                             recoverable=stored is not None)
        except ValueError as error:
            # Very small per-tool budgets may hold a recovery pointer but not a full page header.
            # The original action already succeeded: do not retry it or capture a nested result.
            page = {**envelope, "content": "", "has_more": bool(view.text),
                    "next_cursor": view.cursor(stored.ref, 0) if stored and view.text else None,
                    "guidance": "Page metadata exceeds this tool's budget. Read/search result_ref; "
                                "do not rerun the original action." if stored else
                                "Full result capture failed; omitted content is unavailable. "
                                "Do not rerun the original action."}
            if not fits(page):
                raise ToolOutputError(
                    "Result saved when possible, but budget cannot hold its recovery metadata. "
                    "Do not rerun the original action."
                ) from error
        return ToolExecutionOutcome(
            output=serialize_result(page),
            artifacts=_unique_artifacts(artifacts),
            artifact_capture_error_types=capture_errors,
            source_capture_error_types=source_capture_errors,
            sources=sources,
        )

    def validate(self, call: ToolCall) -> None:
        """在任何策略判断或工具代码运行前校验模型参数."""

        tool = self._registry.get(call.name)
        schema = tool.spec.input_schema
        validator = validator_for(schema)(schema)
        errors: list[ValidationError] = sorted(
            validator.iter_errors(call.arguments), key=lambda item: list(item.absolute_path)
        )
        if errors:
            details = "; ".join(f"{_json_path(error)}: {error.message}" for error in errors)
            raise ToolArgumentsError(f"Invalid arguments for tool {call.name!r}: {details}")
        if isinstance(tool, ArgumentValidatingTool):
            try:
                tool.validate_arguments(call.arguments)
            except ValueError as error:
                raise ToolArgumentsError(
                    f"Invalid arguments for tool {call.name!r}: {error}"
                ) from error

    @staticmethod
    def _validate_output(spec: ToolSpec, result: Any) -> None:
        if not spec.output_schema:
            return
        validator = validator_for(spec.output_schema)(spec.output_schema)
        errors = sorted(validator.iter_errors(result), key=lambda item: list(item.absolute_path))
        if not errors:
            return
        details = "; ".join(f"{_json_path(error)}: {error.message}" for error in errors)
        raise ToolOutputError(f"Invalid output from tool {spec.name!r}: {details}")


def _search_result_index(sources: list[SourceReference], *, budget: int) -> dict[str, Any] | None:
    """Preserve discoverability across long excerpts without growing the preview budget.

    Search identities are untrusted discovery data, not proof of a page read.
    URLs remain exact; entries that cannot fit are explicitly counted as omitted.
    """
    search_sources = [
        source for source in sources if source.kind == SourceReferenceKind.SEARCH_RESULT
    ]
    if not search_sources or budget < 100:
        return None
    entries: list[dict[str, Any]] = []
    index: dict[str, Any] = {"items": entries, "omitted_count": len(search_sources)}
    for source in search_sources:
        candidate = {"rank": source.rank, "title": (source.title or "")[:120], "url": source.url}
        proposed = {"items": [*entries, candidate],
                    "omitted_count": len(search_sources) - len(entries) - 1}
        if len(json.dumps(proposed, ensure_ascii=False).encode("utf-8")) <= budget:
            entries.append(candidate)
            index["omitted_count"] = len(search_sources) - len(entries)
    return index


def _json_path(error: ValidationError) -> str:
    parts = [str(part) for part in error.absolute_path]
    return "$" if not parts else "$." + ".".join(parts)


def _public_error_summary(error: Exception) -> str:
    """Return a bounded message that cannot echo arbitrary tool or Secret content."""

    if isinstance(error, PublicToolError):
        return error.public_summary
    if isinstance(error, httpx.TimeoutException):
        return "The tool exceeded its execution timeout."
    if isinstance(error, httpx.RequestError):
        return PublicToolError(ToolFailureCode.CONNECTION_FAILED).public_summary
    if isinstance(error, FileNotFoundError):
        return "The executable or file was not found."
    if isinstance(error, PermissionError):
        return "Permission was denied."
    if isinstance(error, TimeoutError):
        return "The tool exceeded its execution timeout."
    if isinstance(error, IsADirectoryError):
        return "A file was required but the target is a directory."
    if isinstance(error, NotADirectoryError):
        return "A directory was required but the target is not a directory."
    if isinstance(error, OSError):
        return "The operating system rejected the tool operation."
    return "The tool failed during execution."


def _unique_artifacts(artifacts: list[StoredArtifact]) -> list[StoredArtifact]:
    unique: dict[str, StoredArtifact] = {}
    for artifact in artifacts:
        unique.setdefault(artifact.artifact_id, artifact)
    return list(unique.values())
