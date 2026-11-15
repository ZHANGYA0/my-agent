from __future__ import annotations

from my_agent.domain.models import ModelInputItem, ToolCall, ToolSpec
from scripts.probe_source_recovery import recovery_request


def test_recovery_preserves_original_task_and_tool_pairs_not_exhausted_run_reminder() -> None:
    original = ModelInputItem.message("user", "Find a legal copy of the given work.")
    call = ModelInputItem.tool_call(
        ToolCall(call_id="read", name="web_fetch", arguments={"url": "https://example.org/book"})
    )
    result = ModelInputItem.tool_result("read", "web_fetch", "Connection failed", is_error=True)
    spec = ToolSpec(name="web_search", description="Search", input_schema={})
    request = recovery_request(
        [
            original,
            ModelInputItem.message("assistant", "My guess is 123"),
            call,
            result,
            ModelInputItem.message("user", "The old budget is exhausted; no more tools."),
            ModelInputItem.reasoning("old private reasoning"),
        ],
        "test",
        spec,
    )
    assert request.items == [original, call, result]
    assert request.tool_choice == "required"
    assert request.tools == [spec]
    assert request.max_output_tokens == 16384
