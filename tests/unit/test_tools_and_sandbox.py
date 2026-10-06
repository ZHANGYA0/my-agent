from __future__ import annotations

import asyncio
import hashlib
import io
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from pypdf.errors import PdfReadError

from my_agent.artifacts.local import LocalArtifactStore
from my_agent.artifacts.models import StoredArtifact
from my_agent.domain.events import EventType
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
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.command import (
    RunCommandTool,
    RunHighRiskCommandTool,
    _requires_high_risk_tool,
)
from my_agent.tools.builtin.files import InspectFileTool, ReadTextFileTool, WriteTextFileTool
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
    (tmp_path / ".env").write_text("TOKEN=secret", encoding="utf-8")
    with pytest.raises(PermissionError, match="Sensitive"):
        await reader.execute({"path": ".env"}, context)


@pytest.mark.asyncio
async def test_file_write_is_atomic_preserves_newlines_and_checks_approved_preimage(
    tmp_path: Path,
) -> None:
    target = tmp_path / "notes.txt"
    target.write_bytes(b"before\r\nline\r\n")
    before_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
    tool = WriteTextFileTool()
    context = ToolExecutionContext(
        run_id=uuid4(),
        workspace=tmp_path,
        preconditions={"target_sha256": before_sha256},
    )

    await tool.execute({"path": "notes.txt", "content": "after\nline\n"}, context)

    assert target.read_bytes() == b"after\r\nline\r\n"
    leftovers = await asyncio.to_thread(lambda: list(tmp_path.glob(".notes.txt.*")))
    assert not leftovers
    stale = ToolExecutionContext(
        run_id=uuid4(),
        workspace=tmp_path,
        preconditions={"target_sha256": before_sha256},
    )
    with pytest.raises(RuntimeError, match="changed after approval"):
        await tool.execute({"path": "notes.txt", "content": "stale"}, stale)


@pytest.mark.asyncio
async def test_inspect_file_parses_json_csv_markdown_and_pdf(tmp_path: Path) -> None:
    (tmp_path / "data.json").write_text('{"ready": true}', encoding="utf-8")
    (tmp_path / "sales.csv").write_text("item,amount\nalpha,12\nbeta,30\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Notes\nverified\n", encoding="utf-8")
    (tmp_path / "brief.pdf").write_bytes(_minimal_pdf("Phase 2 PDF evidence"))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = InspectFileTool()

    json_result = await tool.execute({"path": "data.json"}, context)
    csv_result = await tool.execute({"path": "sales.csv"}, context)
    markdown_result = await tool.execute({"path": "notes.md", "max_chars": 7}, context)
    pdf_result = await tool.execute({"path": "brief.pdf"}, context)

    assert json_result["metadata"] == {"root_type": "dict", "item_count": 1}
    assert csv_result["metadata"] == {
        "row_count": 3,
        "column_count": 2,
        "header": ["item", "amount"],
    }
    assert markdown_result["content"] == "# Notes"
    assert markdown_result["truncated"] is True
    assert pdf_result["metadata"] == {"page_count": 1}
    assert "Phase 2 PDF evidence" in str(pdf_result["content"])
    assert all(
        result["validation"] == "parsed"
        for result in (json_result, csv_result, markdown_result, pdf_result)
    )


@pytest.mark.asyncio
async def test_inspect_file_rejects_invalid_or_unsupported_content(tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    (tmp_path / "bad.csv").write_text("a,b\n1\n", encoding="utf-8")
    (tmp_path / "image.png").write_bytes(b"not-an-image")
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4\nnot-a-valid-pdf")
    encrypted = PdfWriter()
    encrypted.add_blank_page(width=100, height=100)
    encrypted.encrypt("secret")
    encrypted_bytes = io.BytesIO()
    encrypted.write(encrypted_bytes)
    (tmp_path / "encrypted.pdf").write_bytes(encrypted_bytes.getvalue())
    (tmp_path / "too-large.txt").write_bytes(b"x" * (10 * 1024 * 1024 + 1))
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    tool = InspectFileTool()

    with pytest.raises(json.JSONDecodeError):
        await tool.execute({"path": "bad.json"}, context)
    with pytest.raises(ValueError, match="inconsistent"):
        await tool.execute({"path": "bad.csv"}, context)
    with pytest.raises(ValueError, match="Unsupported"):
        await tool.execute({"path": "image.png"}, context)
    with pytest.raises(PdfReadError, match=r"EOF marker|Stream has ended"):
        await tool.execute({"path": "bad.pdf"}, context)
    with pytest.raises(ValueError, match="Encrypted"):
        await tool.execute({"path": "encrypted.pdf"}, context)
    with pytest.raises(ValueError, match="10 MiB"):
        await tool.execute({"path": "too-large.txt"}, context)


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
async def test_high_impact_commands_require_dedicated_r3_contract(tmp_path: Path) -> None:
    sandbox = LocalProcessSandbox(tmp_path)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    with pytest.raises(PermissionError, match="run_high_risk_command"):
        await RunCommandTool(sandbox).execute({"executable": "git", "arguments": ["push"]}, context)
    with pytest.raises(PermissionError, match="run_high_risk_command"):
        await RunCommandTool(sandbox).execute(
            {"executable": "git", "arguments": ["-C", ".", "push"]}, context
        )
    assert _requires_high_risk_tool("git", ["-c", "core.fsmonitor=false", "push"])
    assert _requires_high_risk_tool("uv", ["run", "pip", "install", "package"])
    assert _requires_high_risk_tool("python", ["-m", "pip", "install", "package"])
    assert _requires_high_risk_tool("pwsh", ["-Command", "Remove-Item target"])
    assert not _requires_high_risk_tool("git", ["-C", ".", "diff"])
    assert not _requires_high_risk_tool("python", ["-c", "print('ok')"])
    assert RunHighRiskCommandTool(sandbox).spec.risk_level == RiskLevel.R3_DESTRUCTIVE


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
    with pytest.raises(ToolExecutionError, match="TimeoutError") as raised:
        await DefaultToolExecutor(ToolRegistry([slow])).execute(call, context)
    assert raised.value.error_type == "TimeoutError"
    assert raised.value.public_summary == "The tool exceeded its execution timeout."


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


def _minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{number} 0 obj\n".encode())
        content.extend(body)
        content.extend(b"\nendobj\n")
    xref = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    content.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(content)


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

    events = InMemoryEventStore()
    await events.append(
        run_id, EventType.RUN_STARTED,
        {"input": "inspect", "model": "test", "instructions": "safe"},
    )
    await events.append(
        run_id, EventType.TOOL_COMPLETED,
        {"call": {"call_id": "large", "name": "contract_tool", "arguments": {}},
         "output": outcome.output, "artifact_ids": [envelope["artifact_id"]]},
    )
    reader = ReadToolResultTool(result_store, events)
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
