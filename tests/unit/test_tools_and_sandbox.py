from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.models import StoredArtifact
from my_agent.domain.models import (
    RiskLevel,
    ToolCall,
    ToolIdempotency,
    ToolRetryPolicy,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.sandbox.container import DockerContainerSandbox
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest
from my_agent.tools.builtin.files import ReadTextFileTool, WriteTextFileTool
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError, ToolOutputError
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class _ContractTool:
    def __init__(
        self,
        *,
        result: Any = "ok",
        failures: int = 0,
        delay: float = 0,
        max_concurrency: int = 1,
        output_schema: dict[str, Any] | None = None,
        retry: ToolRetryPolicy | None = None,
        has_side_effects: bool = False,
        idempotency: ToolIdempotency = ToolIdempotency.NONE,
        max_result_bytes: int = 65_536,
    ) -> None:
        self.result = result
        self.failures = failures
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self._spec = ToolSpec(
            name="contract_tool",
            version="contract-v1",
            description="Exercise the complete tool contract.",
            input_schema={"type": "object", "additionalProperties": False},
            output_schema=output_schema or {},
            risk_level=RiskLevel.R0_READ_ONLY,
            has_side_effects=has_side_effects,
            idempotency=idempotency,
            timeout_seconds=0.02,
            max_concurrency=max_concurrency,
            retry=retry or ToolRetryPolicy(),
            max_result_bytes=max_result_bytes,
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def execute(self, arguments: dict[str, Any], context: ToolExecutionContext) -> Any:
        del arguments, context
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.calls <= self.failures:
                raise OSError("temporary")
            return self.result
        finally:
            self.active -= 1


class _FailingArtifactStore(LocalArtifactStore):
    async def save_file(
        self,
        run_id,
        call_id,
        path,
        *,
        workspace,
    ) -> StoredArtifact:
        del run_id, call_id, path, workspace
        raise OSError("injected capture failure")


@pytest.mark.asyncio
async def test_file_tools_stay_inside_workspace(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    writer = WriteTextFileTool()
    reader = ReadTextFileTool()

    await writer.execute({"path": "notes/test.txt", "content": "hello"}, context)

    assert await reader.execute({"path": "notes/test.txt"}, context) == "hello"
    with pytest.raises(PermissionError):
        await reader.execute({"path": "../outside.txt"}, context)


@pytest.mark.asyncio
async def test_artifact_capture_failure_does_not_retry_successful_file_write(
    tmp_path: Path,
) -> None:
    registry = ToolRegistry([WriteTextFileTool()])
    executor = DefaultToolExecutor(
        registry,
        artifact_store=_FailingArtifactStore(tmp_path / "artifacts"),
    )

    outcome = await executor.execute_with_artifacts(
        ToolCall(
            call_id="write-once",
            name="write_text_file",
            arguments={"path": "once.txt", "content": "written once"},
        ),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )

    assert json.loads(outcome.output)["characters_written"] == len("written once")
    assert (tmp_path / "once.txt").read_text(encoding="utf-8") == "written once"
    assert outcome.artifacts == []
    assert outcome.artifact_capture_error_types == ["OSError"]


@pytest.mark.asyncio
async def test_local_sandbox_rejects_external_cwd(tmp_path: Path) -> None:
    sandbox = LocalProcessSandbox(tmp_path)
    with pytest.raises(PermissionError):
        await sandbox.execute(
            CommandRequest(executable="python", arguments=["--version"], cwd=tmp_path.parent)
        )


@pytest.mark.asyncio
async def test_container_sandbox_applies_isolation_and_mounts_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[Any, ...]] = []
    stdin_values: list[bytes | None] = []

    class FakeProcess:
        returncode = 0

        async def communicate(self, value: bytes | None = None) -> tuple[bytes, bytes]:
            stdin_values.append(value)
            return b"ok", b""

    async def fake_subprocess(*arguments: Any, **kwargs: Any) -> FakeProcess:
        del kwargs
        commands.append(arguments)
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)
    sandbox = DockerContainerSandbox(tmp_path, docker_executable="docker-test")

    result = await sandbox.execute(
        CommandRequest(
            executable="python",
            arguments=["-c", "print('ok')"],
            cwd=tmp_path,
            environment={"CASE_ID": "sandbox-contract"},
            stdin="request-body",
        )
    )

    command = commands[0]
    assert result.stdout == "ok"
    assert stdin_values == [b"request-body"]
    assert "-i" in command
    assert command[:2] == ("docker-test", "run")
    assert ("--network", "none") == command[command.index("--network") :][:2]
    assert "--read-only" in command
    assert command[command.index("--user") + 1] == "65532:65532"
    assert "no-new-privileges:true" in command
    assert "ALL" in command
    mount = str(command[command.index("--mount") + 1])
    assert f"source={tmp_path}" in mount
    assert "target=/workspace" in mount
    assert "readonly" not in mount
    assert command[-4:] == ("python:3.13-alpine", "python", "-c", "print('ok')")


@pytest.mark.asyncio
async def test_container_read_access_mounts_workspace_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[object, ...]] = []

    class FakeProcess:
        returncode = 0

        async def communicate(self, value: bytes | None = None) -> tuple[bytes, bytes]:
            del value
            return b"ok", b""

    async def fake_subprocess(*arguments: object, **kwargs: object) -> FakeProcess:
        del kwargs
        commands.append(arguments)
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_subprocess)
    sandbox = DockerContainerSandbox(tmp_path, docker_executable="docker-test")
    await sandbox.execute(
        CommandRequest(
            executable="python",
            cwd=tmp_path,
            workspace_access="read",
        )
    )
    command = commands[0]
    mount = str(command[command.index("--mount") + 1])
    assert mount.endswith(",readonly")


def test_container_sandbox_rejects_non_allowlisted_network(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not allowlisted"):
        DockerContainerSandbox(tmp_path, network="bridge")


@pytest.mark.asyncio
async def test_executor_validates_output_timeout_retry_and_concurrency(tmp_path: Path) -> None:
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    retrying = _ContractTool(
        failures=1,
        retry=ToolRetryPolicy(max_attempts=2),
        max_concurrency=1,
        output_schema={"type": "string"},
    )
    executor = DefaultToolExecutor(ToolRegistry([retrying]))
    call = ToolCall(call_id="retry", name="contract_tool")

    results = await asyncio.gather(
        executor.execute(call.model_copy(update={"call_id": "one"}), context),
        executor.execute(call.model_copy(update={"call_id": "two"}), context),
    )

    assert results == ["ok", "ok"]
    assert retrying.calls == 3
    assert retrying.max_active == 1

    invalid = _ContractTool(result={"wrong": True}, output_schema={"type": "string"})
    with pytest.raises(ToolOutputError, match="Invalid output"):
        await DefaultToolExecutor(ToolRegistry([invalid])).execute(call, context)

    slow = _ContractTool(delay=0.1)
    with pytest.raises(ToolExecutionError, match="TimeoutError"):
        await DefaultToolExecutor(ToolRegistry([slow])).execute(call, context)


def test_registry_rejects_retry_for_non_idempotent_side_effect() -> None:
    unsafe = _ContractTool(
        retry=ToolRetryPolicy(max_attempts=2),
        has_side_effects=True,
    )

    with pytest.raises(ValueError, match="cannot retry"):
        ToolRegistry([unsafe])


def test_explicit_side_effect_type_enables_conservative_execution_flags() -> None:
    spec = ToolSpec(
        name="network",
        description="Network read.",
        input_schema={"type": "object"},
        side_effect_type=ToolSideEffect.NETWORK_READ,
    )

    assert spec.has_side_effects is True


@pytest.mark.asyncio
async def test_large_result_is_immutable_and_readable_only_by_own_run(tmp_path: Path) -> None:
    run_id = uuid4()
    context = ToolExecutionContext(run_id=run_id, workspace=tmp_path)
    content = "start-" + ("x" * 2_000) + "-end"
    tool = _ContractTool(
        result=content,
        output_schema={"type": "string"},
        max_result_bytes=1_024,
    )
    result_store = LocalToolResultStore(tmp_path / "results")
    executor = DefaultToolExecutor(ToolRegistry([tool]), result_store=result_store)

    outcome = await executor.execute_with_artifacts(
        ToolCall(call_id="large", name="contract_tool"), context
    )
    envelope = json.loads(outcome.output)
    assert envelope["truncated"] is True
    assert envelope["total_bytes"] == len(content.encode())
    assert envelope["preview"].startswith("start-")
    assert envelope["result_ref"].startswith(f"tool-result://{run_id}/")
    assert [artifact.artifact_id for artifact in outcome.artifacts] == [envelope["artifact_id"]]
    assert "tool_result_read" in envelope["available_operations"]

    reader = ReadToolResultTool(result_store)
    chunk = await reader.execute(
        {
            "ref": envelope["result_ref"],
            "offset_bytes": len(content.encode()) - 8,
            "limit_bytes": 8,
        },
        context,
    )
    assert chunk["content"].endswith("-end")
    assert chunk["has_more"] is False
    with pytest.raises(PermissionError):
        await reader.execute(
            {"ref": envelope["result_ref"]},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
