from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.domain.events import EventType
from my_agent.domain.models import ApprovalDecision, ModelRequest, ModelResponse, ToolCall
from my_agent.models.providers.demo import DemoProvider
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError
from my_agent.tools.external_protocol import WebDownloadResult
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from scripts.run_gaia_eval import (
    reviewed_unreviewed_denial_reason,
    reviewed_web_download_digest,
)


class _NoNetwork:
    calls = 0

    async def download(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("Existing local file must not trigger a network read")


class _Provider(DemoProvider):
    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="download",
                        name="web_download",
                        arguments={
                            "url": "https://example.org/reference.gz",
                            "path": "existing.gz",
                        },
                    )
                ]
            )
        return ModelResponse(final_text="recovered")


async def _paused(tmp_path: Path):
    (tmp_path / "existing.gz").write_bytes(b"preserve existing evidence")
    backend, provider = _NoNetwork(), _Provider()
    registry = ToolRegistry([WebDownloadTool(backend)])
    source = InMemoryEventStore()
    service = AgentService(
        AgentLoop(
            provider=provider,
            context_builder=DefaultContextBuilder(),
            registry=registry,
            executor=DefaultToolExecutor(registry),
            policy=DefaultPolicyEngine(),
            event_store=source,
            options=RunOptions(workspace=tmp_path, max_turns=5),
        ),
        source,
    )
    view = await service.start("original", model="demo", instructions="rules")
    assert view.state.status.value == "paused"
    return service, view, provider, backend


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_reason", [False, True])
async def test_denial_reason_reaches_next_model_without_broadening_approval(
    tmp_path: Path,
    explicit_reason: bool,
) -> None:
    service, view, provider, backend = await _paused(tmp_path)
    assert reviewed_web_download_digest(view, tmp_path) is None
    reason = reviewed_unreviewed_denial_reason(view, tmp_path) if explicit_reason else None
    if explicit_reason:
        assert reason and "destination_already_exists" in reason and "Inspect" in reason
    result = await service.resume(view.state.run_id, ApprovalDecision.DENY, denial_reason=reason)
    assert result.state.output == "recovered"
    denied = next(event for event in result.events if event.type == EventType.TOOL_DENIED)
    assert denied.payload["reason"] == (reason or "Denied by user.")
    feedback = [item.content for item in provider.requests[-1].items if item.kind == "tool_result"]
    assert feedback == [reason or "Denied by user."]
    assert backend.calls == 0
    assert (tmp_path / "existing.gz").read_bytes() == b"preserve existing evidence"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision,reason",
    [
        (ApprovalDecision.APPROVE, "reason is not permission"),
        (ApprovalDecision.DENY, ""),
        (ApprovalDecision.DENY, "x" * 1025),
    ],
)
async def test_invalid_reason_cannot_authorize_or_change_pending_action(
    tmp_path: Path,
    decision: ApprovalDecision,
    reason: str,
) -> None:
    service, view, _, backend = await _paused(tmp_path)
    with pytest.raises(ValueError, match="denial_reason"):
        await service.resume(view.state.run_id, decision, denial_reason=reason)
    current = await service.get(view.state.run_id)
    assert current.state.status.value == "paused" and len(current.events) == len(view.events)
    assert backend.calls == 0


@pytest.mark.asyncio
async def test_existing_download_guard_has_safe_actionable_error_and_preserves_file(tmp_path):
    backend = _NoNetwork()
    tool = WebDownloadTool(backend)
    (tmp_path / "existing.gz").write_bytes(b"preserve")
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(
                call_id="existing",
                name="web_download",
                arguments={"url": "https://example.org/file.gz", "path": "existing.gz"},
            ),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert "destination_already_exists" in caught.value.public_summary
    assert "did not overwrite" in caught.value.public_summary
    assert "Inspect" in caught.value.public_summary
    assert str(tmp_path) not in caught.value.public_summary
    assert backend.calls == 0 and (tmp_path / "existing.gz").read_bytes() == b"preserve"


@pytest.mark.asyncio
async def test_timeout_after_save_requires_inspection_not_repeat_or_overwrite(tmp_path):
    class SuccessClient:
        calls = 0

        async def download(self, url, **kwargs):
            self.calls += 1
            return WebDownloadResult(
                url=url,
                status_code=200,
                content_type="application/octet-stream",
                content=b"known complete data",
            )

    class ShortDeadlineDownload(WebDownloadTool):
        @property
        def spec(self):
            return super().spec.model_copy(update={"timeout_seconds": 0.02})

    async def slow_saved_progress(progress):
        if progress.message == "saved":
            await asyncio.sleep(1)

    client = SuccessClient()
    tool = ShortDeadlineDownload(client)
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    call = ToolCall(
        call_id="saved",
        name="web_download",
        arguments={
            "url": "https://example.org/file",
            "path": "complete.bin",
        },
    )
    context = ToolExecutionContext(
        run_id=uuid4(), workspace=tmp_path, progress_reporter=slow_saved_progress
    )
    with pytest.raises(ToolExecutionError) as first:
        await executor.execute(call, context)
    assert first.value.error_type == "TimeoutError"
    assert (tmp_path / "complete.bin").read_bytes() == b"known complete data"
    with pytest.raises(ToolExecutionError) as retry:
        await executor.execute(call, context.model_copy(update={"progress_reporter": None}))
    assert "destination_already_exists" in retry.value.public_summary
    assert client.calls == 1
