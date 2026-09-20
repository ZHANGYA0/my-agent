"""统一工具执行和结果序列化."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

from jsonschema.exceptions import ValidationError
from jsonschema.validators import validator_for
from pydantic import BaseModel, Field

from my_agent.artifacts.models import ArtifactLineage, StoredArtifact
from my_agent.artifacts.protocol import ArtifactBlobStore
from my_agent.domain.models import (
    SourceReference,
    ToolCall,
    ToolIdempotency,
    ToolSpec,
)
from my_agent.tools.protocol import SourceProducingTool, ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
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
    """模型工具参数不符合公开 JSON Schema."""

    pass


class ToolOutputError(ToolExecutionError):
    """工具返回值不符合声明的 output Schema。"""

    pass


class ToolExecutionOutcome(BaseModel):
    """工具公开输出与同次执行捕获的 Artifact 元数据。"""

    output: str
    artifacts: list[StoredArtifact] = Field(default_factory=lambda: list[StoredArtifact]())
    artifact_capture_error_types: list[str] = Field(default_factory=lambda: list[str]())
    sources: list[SourceReference] = Field(default_factory=lambda: list[SourceReference]())


class DefaultToolExecutor:
    """调用注册工具, 并保证返回值能进入 JSON 事件和模型上下文."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        result_store: ToolResultStore | None = None,
        artifact_store: ArtifactBlobStore | None = None,
    ) -> None:
        self._registry = registry
        self._result_store = result_store
        self._artifact_store = artifact_store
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
        sources = tool.source_references(result) if isinstance(tool, SourceProducingTool) else []
        artifacts: list[StoredArtifact] = []
        capture_errors: list[str] = []
        typed_result = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        if (
            self._artifact_store is not None
            and "workspace:write" in spec.resource_scopes
            and isinstance(typed_result.get("path"), str)
        ):
            try:
                stored = await self._artifact_store.save_file(
                    context.run_id,
                    call.call_id,
                    Path(str(typed_result["path"])),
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
        serialized = (
            result
            if isinstance(result, str)
            else json.dumps(result, ensure_ascii=False, default=str)
        )
        raw = serialized.encode("utf-8")
        if len(raw) <= spec.max_result_bytes:
            return ToolExecutionOutcome(
                output=serialized,
                artifacts=artifacts,
                artifact_capture_error_types=capture_errors,
                sources=sources,
            )
        if self._result_store is None:
            raise ToolOutputError(
                f"Tool {call.name!r} returned {len(raw)} bytes, above its "
                f"{spec.max_result_bytes}-byte limit, and no result store is configured."
            )
        content_type = "text/plain" if isinstance(result, str) else "application/json"
        stored = await self._result_store.save_text(
            context.run_id,
            call.call_id,
            serialized,
            media_type=content_type,
            filename=f"tool-result-{call.call_id}.txt",
        )
        artifacts.append(StoredArtifact.model_validate(stored.model_dump()))
        preview_raw = raw[: spec.max_result_bytes]
        preview = preview_raw.decode("utf-8", errors="replace")
        return ToolExecutionOutcome(
            output=json.dumps(
                {
                    "status": "completed",
                    "content_type": content_type,
                    "truncated": True,
                    "result_ref": stored.ref,
                    "artifact_id": stored.artifact_id,
                    "total_bytes": stored.total_bytes,
                    "sha256": stored.sha256,
                    "visible_range": {
                        "offset_bytes": 0,
                        "returned_bytes": len(preview_raw),
                    },
                    "preview": preview,
                    "available_operations": ["tool_result_read"],
                    "guidance": (
                        "The preview is incomplete. Read the stored result before concluding "
                        "that information is absent; do not rerun the original tool only to "
                        "recover omitted output."
                    ),
                },
                ensure_ascii=False,
            ),
            artifacts=_unique_artifacts(artifacts),
            artifact_capture_error_types=capture_errors,
            sources=sources,
        )

    def validate(self, call: ToolCall) -> None:
        """在任何策略判断或工具代码运行前校验模型参数."""

        schema = self._registry.get(call.name).spec.input_schema
        validator = validator_for(schema)(schema)
        errors: list[ValidationError] = sorted(
            validator.iter_errors(call.arguments), key=lambda item: list(item.absolute_path)
        )
        if not errors:
            return
        details = "; ".join(f"{_json_path(error)}: {error.message}" for error in errors)
        raise ToolArgumentsError(f"Invalid arguments for tool {call.name!r}: {details}")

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


def _json_path(error: ValidationError) -> str:
    parts = [str(part) for part in error.absolute_path]
    return "$" if not parts else "$." + ".".join(parts)


def _public_error_summary(error: Exception) -> str:
    """Return a bounded message that cannot echo arbitrary tool or Secret content."""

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
