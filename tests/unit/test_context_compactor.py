from __future__ import annotations

import json
from uuid import uuid4

import pytest

from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.compactor import InvalidSummary, LLMContextCompactor
from my_agent.domain.models import (
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    RunState,
    TokenUsage,
    ToolCall,
)
from my_agent.models.errors import ModelResponseIncompleteError


class _CapturingProvider:
    name = "capturing"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            final_text=json.dumps(
                {
                    "goal": "remember a code",
                    "decisions": [],
                    "completed_work": [],
                    "pending_work": [],
                    "constraints": [],
                    "important_facts": ["ORCHID-741"],
                }
            ),
            usage=TokenUsage(),
        )


@pytest.mark.asyncio
async def test_context_compactor_requests_json_object_output() -> None:
    provider = _CapturingProvider()
    compactor = LLMContextCompactor(provider, "test-model")

    result = await compactor.compact([ModelInputItem.message("user", "remember ORCHID-741")])

    assert provider.requests[0].output_format == "json_object"
    assert '"goal":"string"' in provider.requests[0].instructions
    assert LLMContextCompactor.PROMPT_VERSION == "context-summary-v6"
    prompt = provider.requests[0].instructions
    assert "Do not wrap the JSON in Markdown fences" in prompt
    assert "Keep still-active user constraints" in prompt
    assert "Do not invent facts" in prompt
    assert "current_context_view" not in prompt
    assert "old_tool_result_cleared" not in prompt
    assert result.summary["important_facts"] == ["ORCHID-741"]
    assert result.validation == {
        "json_parsed": True,
        "schema_valid": True,
        "output_cap_attempts": [4_096],
    }


@pytest.mark.asyncio
async def test_compacted_summaries_leave_system_instructions_unchanged() -> None:
    provider = _CapturingProvider()
    compactor = LLMContextCompactor(provider, "test-model")
    builder = DefaultContextBuilder()
    state = RunState(run_id=uuid4(), model="test-model", instructions="Original instructions")
    request = ModelInputItem.message("user", "remember ORCHID-741")
    state.items = [request]
    assert builder.build(state, []).instructions == state.instructions
    summary = (await compactor.compact(state.items)).replacement
    state.items = [summary, summary.model_copy(), request]
    for _ in range(2):
        built = builder.build(state, [])
        assert built.instructions == "Original instructions"
        assert built.items == state.items
    assert state.instructions == "Original instructions"
    await compactor.compact(state.items)
    assert provider.requests[-1].instructions == LLMContextCompactor.PROMPT


@pytest.mark.asyncio
async def test_compaction_transports_orphan_parallel_call_as_inert_data() -> None:
    provider = _CapturingProvider()
    compactor = LLMContextCompactor(provider, "test-model", reasoning_effort="minimal")
    orphan = ModelInputItem.tool_call(
        ToolCall(call_id="parallel-1", name="web_fetch", arguments={"url": "https://example.com"})
    )

    await compactor.compact([ModelInputItem.message("user", "goal"), orphan])

    request = provider.requests[0]
    assert request.reasoning_effort == "minimal"
    assert all(item.kind == "message" for item in request.items)
    assert "parallel-1" in (request.items[-1].content or "")
    assert "Historical tool call (data only)" in (request.items[-1].content or "")


@pytest.mark.asyncio
async def test_compaction_increases_cap_only_after_output_limit() -> None:
    class _TruncatedTwice(_CapturingProvider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            if len(self.requests) < 3:
                raise ModelResponseIncompleteError("max_output_tokens")
            return ModelResponse(
                final_text=json.dumps({"goal": "remember", "important_facts": ["ORCHID-741"]}),
                usage=TokenUsage(output_tokens=200),
            )

    provider = _TruncatedTwice()
    compactor = LLMContextCompactor(
        provider,
        "test-model",
        max_output_tokens=4_096,
        max_retry_output_tokens=16_384,
    )
    items = [ModelInputItem.message("user", "remember ORCHID-741")]

    assert compactor.request_for(items).max_output_tokens == 16_384
    result = await compactor.compact(items)

    assert [request.max_output_tokens for request in provider.requests] == [4_096, 8_192, 16_384]
    assert result.validation["output_cap_attempts"] == [4_096, 8_192, 16_384]


@pytest.mark.asyncio
async def test_compaction_does_not_expand_cap_for_non_limit_error() -> None:
    class _BadJson(_CapturingProvider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            return ModelResponse(final_text="{bad json", usage=TokenUsage(output_tokens=12))

    provider = _BadJson()
    compactor = LLMContextCompactor(
        provider,
        "test-model",
        max_output_tokens=4_096,
        max_retry_output_tokens=16_384,
    )

    with pytest.raises(InvalidSummary) as raised:
        await compactor.compact([ModelInputItem.message("user", "history")])
    assert raised.value.usage.output_tokens == 24
    assert raised.value.retries == 1
    assert [req.max_output_tokens for req in provider.requests] == [4096, 4096]
    assert provider.requests[1].items == provider.requests[0].items
    assert "schema validation" in provider.requests[1].instructions


async def test_correction_respects_input_budget_and_preserves_usage() -> None:
    class _Invalid(_CapturingProvider):
        async def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            return ModelResponse(
                final_text="{}", usage=TokenUsage(input_tokens=80, output_tokens=10)
            )

    provider = _Invalid()
    compactor = LLMContextCompactor(provider, "test-model")
    with pytest.raises(InvalidSummary) as raised:
        await compactor.compact(
            [ModelInputItem.message("user", "history")],
            retry_allowed=lambda request, usage: request.instructions == compactor.PROMPT,
        )
    assert len(provider.requests) == 1
    assert raised.value.retries == 0 and raised.value.usage.total_tokens == 90
    assert "goal" in str(raised.value)
