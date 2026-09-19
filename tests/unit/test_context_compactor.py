from __future__ import annotations

import json

import pytest

from my_agent.context.compactor import LLMContextCompactor
from my_agent.domain.models import (
    ModelInputItem,
    ModelRequest,
    ModelResponse,
    TokenUsage,
)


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
    assert LLMContextCompactor.PROMPT_VERSION == "context-summary-v3"
    assert result.summary["important_facts"] == ["ORCHID-741"]
    assert result.validation == {"json_parsed": True, "schema_valid": True}
