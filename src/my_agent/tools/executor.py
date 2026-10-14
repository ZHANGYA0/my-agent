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
from my_agent.tools.failures import (
    HttpErrorEvidence,
    PublicToolError,
    ToolFailureCode,
)
from my_agent.tools.protocol import (
    ArgumentValidatingTool,
    BoundedResultTool,
    SourceProducingTool,
    ToolExecutionContext,
)
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import (
    ResultFits,
    result_fits,
    serialize_result,
)
from my_agent.tools.results import ToolResultStore


class ToolExecutionError(RuntimeError):
    """屏蔽具体工具异常类型的统一执行错误."""

    def __init__(
        self,
        message: str,
        *,
        error_type: str | None = None,
        public_summary: str | None = None,
        source_response: HttpErrorEvidence | None = None,
        output: str | None = None,
        artifact_ids: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type or type(self).__name__
        self.public_summary = public_summary or "The tool failed during execution."
        self.source_response = source_response
        self.output = output
        self.artifact_ids = artifact_ids or []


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
                        summary = _public_error_summary(error)
                        evidence = (error.source_response
                                    if isinstance(error, PublicToolError) else None)
                        output, evidence, artifact_ids = await self._failure_output(
                            call, context, type(error).__name__, summary, evidence, fits,
                        )
                        raise ToolExecutionError(
                            f"{type(error).__name__}: {summary}",
                            error_type=type(error).__name__,
                            public_summary=summary, source_response=evidence,
                            output=output, artifact_ids=artifact_ids,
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
        # Preserve the full output in runtime events. Only ContextBuilder limits
        # delivery to the model; stored artifacts are an additional durable copy.
        return ToolExecutionOutcome(
            output=serialized,
            artifacts=_unique_artifacts(artifacts),
            artifact_capture_error_types=capture_errors,
            source_capture_error_types=source_capture_errors,
            sources=sources,
        )

    async def _failure_output(
        self, call: ToolCall, context: ToolExecutionContext, error_type: str,
        summary: str, evidence: HttpErrorEvidence | None, fits: ResultFits,
    ) -> tuple[str | None, HttpErrorEvidence | None, list[str]]:
        """Keep full redacted failure evidence; delivery is a context concern."""
        if evidence is None:
            return None, None, []
        envelope: dict[str, Any] = {
            "error_type": error_type, "guidance": summary,
            "source_response": evidence.model_dump(mode="json"),
        }
        artifact_ids: list[str] = []
        if not fits(envelope) and self._result_store is not None:
            try:
                stored = await self._result_store.save_text(
                    context.run_id, call.call_id, serialize_result(envelope),
                    media_type="application/json", filename=f"tool-error-{call.call_id}.txt",
                )
                artifact_ids.append(stored.artifact_id)
            except Exception as error:
                # The full redacted output still survives in TOOL_FAILED. Do
                # not call it irrecoverable or rerun the failed remote request.
                envelope["capture_error"] = type(error).__name__
        return serialize_result(envelope), evidence, artifact_ids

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
    if isinstance(error, httpx.ConnectTimeout):
        return ("[connection_failed] stage=connection_setup_timeout. No HTTP response was "
                "received. This alone does not identify DNS, TCP, TLS, or the responsible "
                "network. Check connectivity or use another authorized method; "
                "a smaller query is not an established fix. Avoid unchanged retries.")
    if isinstance(error, httpx.ReadTimeout):
        return ("[connection_failed] stage=response_read_timeout. Reading the response timed "
                "out; complete source content was not verified. Retry later or use another "
                "authorized retrieval method. Do not infer an empty source or an oversized "
                "query from this timeout alone; avoid repeated unchanged requests.")
    if isinstance(error, httpx.TimeoutException):
        return ("The tool exceeded its execution timeout. Check service availability; reduce "
                "request scope if appropriate or use another authorized method. Inspect state "
                "before retrying an action that may have side effects.")
    if isinstance(error, httpx.RequestError):
        return PublicToolError(ToolFailureCode.CONNECTION_FAILED).public_summary
    if isinstance(error, FileNotFoundError):
        return ("The executable or file was not found. Check the workspace path or installed "
                "tool using available inspection tools before correcting the request.")
    if isinstance(error, PermissionError):
        return ("Permission was denied. Check the configured workspace and authorization; "
                "use an authorized target or report the blocker. Do not weaken access controls.")
    if isinstance(error, TimeoutError):
        return ("The tool exceeded its execution timeout. Check service availability; reduce "
                "request scope if appropriate or use another authorized method. Inspect state "
                "before retrying an action that may have side effects.")
    if isinstance(error, IsADirectoryError):
        return ("A file was required but the target is a directory. Inspect the directory "
                "and choose the intended file before retrying.")
    if isinstance(error, NotADirectoryError):
        return ("A directory was required but the target is not a directory. Check the path "
                "and choose the intended directory before retrying.")
    if isinstance(error, OSError):
        return ("The operating system rejected the tool operation. Check the target, resources "
                "and permissions; inspect state before retrying a side-effecting action.")
    return ("The tool failed during execution. Check arguments and the tool contract. "
            "The cause is unknown; inspect state before retrying a side-effecting action, "
            "avoid unchanged retries, and report the limitation if no safe recovery is known.")


def _unique_artifacts(artifacts: list[StoredArtifact]) -> list[StoredArtifact]:
    unique: dict[str, StoredArtifact] = {}
    for artifact in artifacts:
        unique.setdefault(artifact.artifact_id, artifact)
    return list(unique.values())
