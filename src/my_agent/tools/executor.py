"""统一工具执行和结果序列化."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, urlsplit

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
from my_agent.observability.api_capture import api_capture_scope
from my_agent.tools.failures import (
    HttpErrorEvidence,
    PublicToolError,
    ToolFailureCode,
)
from my_agent.tools.protocol import (
    ArgumentValidatingTool,
    BoundedResultTool,
    HumanInputTool,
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
    human_input_request: dict[str, Any] | None = None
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
        fits = result_fits(
            spec.name,
            call.call_id,
            max_bytes=spec.max_result_bytes,
            estimator=self._token_estimator,
        )
        context = context.model_copy(
            update={
                "result_output_fits": fits,
                "result_ref": f"tool-event://{context.run_id}/{call.call_id}",
            }
        )
        semaphore = self._semaphores.setdefault(spec.name, asyncio.Semaphore(spec.max_concurrency))
        result: Any = None
        async with semaphore:
            for attempt in range(1, spec.retry.max_attempts + 1):
                try:
                    async with asyncio.timeout(spec.timeout_seconds):
                        with api_capture_scope(tool_attempt=attempt):
                            result = await tool.execute(call.arguments, context)
                    break
                except Exception as error:
                    retry_safe = (
                        not spec.has_side_effects or spec.idempotency != ToolIdempotency.NONE
                    )
                    if attempt >= spec.retry.max_attempts or not retry_safe:
                        summary = _public_error_summary(error)
                        evidence = (
                            error.source_response if isinstance(error, PublicToolError) else None
                        )
                        output, evidence, artifact_ids = await self._failure_output(
                            call,
                            context,
                            type(error).__name__,
                            summary,
                            evidence,
                            fits,
                        )
                        raise ToolExecutionError(
                            f"{type(error).__name__}: {summary}",
                            error_type=type(error).__name__,
                            public_summary=summary,
                            source_response=evidence,
                            output=output,
                            artifact_ids=artifact_ids,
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
        human_request = (
            {"tool_name": spec.name, "request": tool.human_input_request(result)}
            if isinstance(tool, HumanInputTool)
            else None
        )
        if isinstance(tool, BoundedResultTool) and tool.bounded_output and not fits(result):
            raise ToolOutputError(
                "Bounded result tool exceeded its output budget; output was not recursively stored."
            )
        if fits(result):
            return ToolExecutionOutcome(
                output=serialized,
                human_input_request=human_request,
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
            human_input_request=human_request,
            artifacts=_unique_artifacts(artifacts),
            artifact_capture_error_types=capture_errors,
            source_capture_error_types=source_capture_errors,
            sources=sources,
        )

    async def resume_human(
        self, request: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        tool = self._registry.get(str(request["tool_name"]))
        if not isinstance(tool, HumanInputTool):
            raise ValueError("The original human-input tool is no longer available.")
        return await tool.resume_human(request["request"], context)

    async def _failure_output(
        self,
        call: ToolCall,
        context: ToolExecutionContext,
        error_type: str,
        summary: str,
        evidence: HttpErrorEvidence | None,
        fits: ResultFits,
    ) -> tuple[str | None, HttpErrorEvidence | None, list[str]]:
        """Keep full redacted failure evidence; delivery is a context concern."""
        if evidence is None:
            return None, None, []
        envelope: dict[str, Any] = {
            "error_type": error_type,
            "guidance": summary,
            "source_response": evidence.model_dump(mode="json"),
        }
        artifact_ids: list[str] = []
        if not fits(envelope) and self._result_store is not None:
            try:
                stored = await self._result_store.save_text(
                    context.run_id,
                    call.call_id,
                    serialize_result(envelope),
                    media_type="application/json",
                    filename=f"tool-error-{call.call_id}.txt",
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
        if "network:http:read" in tool.spec.resource_scopes:
            _validate_record_page_sizes(call.arguments, tool.spec.record_page_url_fields)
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


def _validate_record_page_sizes(arguments: dict[str, Any], url_fields: list[str]) -> None:
    """Bound explicit common record-count URL parameters, not ambiguous units.

    This is an operational guard, not a universal API parser or security boundary.
    Custom aliases, opaque cursors, command programs and remote redirects are not
    interpreted. Never rewrite the URL or echo credentials from its query string.
    """
    targets: list[tuple[str, str]] = []
    for field in url_fields:
        value = arguments.get(field)
        if isinstance(value, str):
            targets.append((field, value))
        elif isinstance(value, list):
            targets.extend(
                (f"{field}[{index}]", url)
                for index, url in enumerate(cast(list[object], value))
                if isinstance(url, str)
            )
    for location, url in targets:
        try:
            parts = urlsplit(url)
        except ValueError:
            # The owning transport retains responsibility for URL validation.
            continue
        if parts.scheme.casefold() not in {"http", "https"}:
            continue
        for name, value in parse_qsl(parts.query, keep_blank_values=True):
            key = name.casefold().replace("_", "").replace("-", "")
            if key not in {"perpage", "pagesize", "page[size]"}:
                continue
            count = value.strip().lstrip("+")
            if not count.isascii() or not count.isdecimal():
                continue
            # String comparison also handles huge integers without int() limits.
            count = count.lstrip("0") or "0"
            if len(count) < 4 or (len(count) == 4 and count <= "2000"):
                continue
            raise ToolArgumentsError(
                f"[record_page_size_exceeded] {location} exceeds the local runtime's "
                "2000-record page request cap. The request was not sent. This is not a "
                "service response or proof of source truncation. Normally "
                "request 500 records per page, never more than 2000, and honor smaller "
                "service limits. Reduce the documented page-size parameter, then follow "
                "source continuation metadata until the required scope is covered. "
                "This is source record pagination, not local tool-result delivery pagination."
            )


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
        proposed = {
            "items": [*entries, candidate],
            "omitted_count": len(search_sources) - len(entries) - 1,
        }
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
        return "[connection_failed] stage=connection_setup_timeout. No HTTP response was received."
    if isinstance(error, httpx.ReadTimeout):
        return "[connection_failed] stage=response_read_timeout. Reading the response timed out."
    if isinstance(error, httpx.TimeoutException):
        return (
            "[connection_failed] stage=transport_timeout. "
            "The external request timed out. Side effects may already have occurred."
        )
    if isinstance(error, httpx.RequestError):
        return PublicToolError(ToolFailureCode.CONNECTION_FAILED).public_summary
    if isinstance(error, FileNotFoundError):
        return "The executable or file was not found."
    if isinstance(error, PermissionError):
        return (
            "Permission was denied. Check the configured workspace and authorization; "
            "use an authorized target or report the blocker. Do not weaken access controls."
        )
    if isinstance(error, TimeoutError):
        return "The tool exceeded its execution timeout. Side effects may already have occurred."
    if isinstance(error, IsADirectoryError):
        return "A file was required but the target is a directory."
    if isinstance(error, NotADirectoryError):
        return "A directory was required but the target is not a directory."
    if isinstance(error, OSError):
        return (
            "The operating system rejected the tool operation. "
            "Side effects may already have occurred."
        )
    return "The tool failed during execution. Side effects may already have occurred."


def _unique_artifacts(artifacts: list[StoredArtifact]) -> list[StoredArtifact]:
    unique: dict[str, StoredArtifact] = {}
    for artifact in artifacts:
        unique.setdefault(artifact.artifact_id, artifact)
    return list(unique.values())
