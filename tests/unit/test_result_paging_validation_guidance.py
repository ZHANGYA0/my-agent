from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.domain.models import ToolCall
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.results import ReadToolResultTool
from my_agent.tools.executor import DefaultToolExecutor, ToolArgumentsError
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


@pytest.mark.parametrize(
    "arguments,message",
    [
        ({"cursor": "received-cursor", "start_line": 80}, "Use cursor or start_line"),
        ({"cursor": "received-cursor", "offset_bytes": 0}, "Do not mix line/cursor"),
        ({"tail_bytes": 50, "offset_bytes": 0}, "Use tail_bytes or offset_bytes"),
    ],
)
def test_invalid_paging_combinations_have_actionable_preflight_error(
    tmp_path: Path,
    arguments: dict[str, str | int],
    message: str,
) -> None:
    tool = ReadToolResultTool(LocalToolResultStore(tmp_path), InMemoryEventStore())
    executor = DefaultToolExecutor(ToolRegistry([tool]))
    with pytest.raises(ToolArgumentsError, match=message):
        executor.validate(
            ToolCall(
                call_id="read",
                name="tool_result_read",
                arguments={"ref": "tool-result://copy-the-received-reference", **arguments},
            )
        )
