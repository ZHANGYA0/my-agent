from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from my_agent.context.tool_delivery import project_tool_result
from my_agent.context.tool_text import decode_tool_result
from my_agent.domain.models import ModelInputItem, ToolCall
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.external_protocol import (
    BrowserInteractionResult,
    BrowserInteractionStep,
    MediaSeekObservation,
)
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.result_paging import result_fits
from my_agent.tools.results import LocalToolResultStore


class _MediaPage:
    def __init__(self, *, large: bool) -> None:
        self.calls = 0
        self.result = BrowserInteractionResult(
            url="https://example.org/training-video",
            title="Unrelated training page",
            html="<script>seek settings; " + "x" * (90_000 if large else 10) + "</script>",
            truncated=False,
            path="frames/training.png",
            media_observations=[
                MediaSeekObservation(
                    selector="video",
                    requested_seconds=12.5,
                    actual_seconds=12.5,
                    frame_time_seconds=12.48,
                    duration_seconds=90,
                    ready_state=4,
                )
            ],
        )

    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
    ) -> BrowserInteractionResult:
        self.calls += 1
        return self.result


@pytest.mark.asyncio
@pytest.mark.parametrize("capture_available", [True, False])
async def test_long_browser_result_keeps_media_evidence_in_first_response(
    tmp_path: Path,
    capture_available: bool,
) -> None:
    backend = _MediaPage(large=True)
    store = LocalToolResultStore(tmp_path / "results") if capture_available else None
    executor = DefaultToolExecutor(
        ToolRegistry([BrowserInteractTool(backend)]),
        result_store=store,
    )
    run_id = uuid4()
    outcome = await executor.execute_with_artifacts(
        ToolCall(
            call_id="capture",
            name="browser_interact",
            arguments={
                "url": backend.result.url,
                "steps": [
                    {"action": "seek", "selector": "video", "time_seconds": 12.5},
                    {"action": "screenshot", "destination": "frames/training.png"},
                ],
            },
        ),
        ToolExecutionContext(run_id=run_id, workspace=tmp_path),
    )
    assert decode_tool_result(outcome.output) == backend.result.model_dump(mode="json")
    first: dict[str, Any] = decode_tool_result(
        project_tool_result(
            ModelInputItem.tool_result("capture", "browser_interact", outcome.output),
            run_id,
            BrowserInteractTool(backend).spec,
        ).content
        or "{}"
    )
    assert first["delivery_status"] == "partial"
    assert first["recoverable"] is True  # Complete runtime event is the recovery fallback.
    assert first["path"] == "frames/training.png"
    assert first["media_observations"] == [
        item.model_dump(mode="json") for item in backend.result.media_observations
    ]
    assert result_fits("browser_interact", "capture", max_bytes=300_000)(first)
    assert backend.calls == 1
    if store is not None:
        original = await store.read_text(
            f"tool-result://{run_id}/{outcome.artifacts[0].sha256}",
            run_id=run_id,
            offset_bytes=0,
            limit_bytes=first["total_bytes"],
        )
        assert decode_tool_result(original.content) == backend.result.model_dump(mode="json")


@pytest.mark.asyncio
async def test_small_browser_result_remains_unchanged(tmp_path: Path) -> None:
    backend = _MediaPage(large=False)
    executor = DefaultToolExecutor(ToolRegistry([BrowserInteractTool(backend)]))
    output = await executor.execute(
        ToolCall(
            call_id="small",
            name="browser_interact",
            arguments={
                "url": backend.result.url,
                "steps": [{"action": "wait", "wait_ms": 0}],
            },
        ),
        ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
    )
    assert decode_tool_result(output) == backend.result.model_dump(mode="json")
    assert backend.calls == 1
