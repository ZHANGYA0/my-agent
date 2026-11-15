from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.context.compactor import LLMContextCompactor
from my_agent.domain.models import ModelInputItem, RunBudget
from my_agent.models.gateway import ModelGateway


@pytest.mark.asyncio
async def test_summary_has_its_own_output_limit_and_input_budget(tmp_path: Path) -> None:
    container = await build_container(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
            model_context_window_tokens=16_384,
            max_output_tokens_per_call=2_048,
        )
    )
    try:
        runtime = container.runtime
        compactor = runtime._context_compactor
        assert isinstance(compactor, LLMContextCompactor)
        summary_request = compactor.request_for([ModelInputItem.message("user", "history")])

        assert runtime._options.max_output_tokens_per_call == 2_048
        assert summary_request.max_output_tokens == 4_096
        summary_budget = runtime._v2_context_budget(summary_request, RunBudget(), 4_096)
        assert summary_budget.input_budget == 10_240
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_deepseek_known_model_uses_profile_limits(tmp_path: Path) -> None:
    container = await build_container(
        Settings(
            provider="deepseek",
            deepseek_api_key="not-used-in-test",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'deepseek.db').as_posix()}",
        )
    )
    try:
        runtime = container.runtime
        assert runtime._options.model_context_window_tokens == 1_048_576
        assert runtime._options.max_output_tokens_per_call == 65_536
        assert isinstance(runtime._provider, ModelGateway)
        assert runtime._provider._options.timeout_seconds == 120.0
        compactor = runtime._context_compactor
        assert isinstance(compactor, LLMContextCompactor)
        request = compactor.request_for([ModelInputItem.message("user", "history")])
        # Capacity reserves the largest retry, while the first call uses 25%.
        assert request.max_output_tokens == 65_536
        assert compactor._max_output_tokens == 16_384
        assert runtime._v2_context_budget(request, RunBudget(), 65_536).input_budget == 933_888
        assert request.reasoning_effort == "minimal"
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_volcengine_model_switch_updates_runtime_limits(tmp_path: Path) -> None:
    for model, expected_window, expected_output in (
        ("deepseek-v4.1-flash", 1_024_000, 65_536),
        ("ark-code-latest", 256_000, 32_000),
    ):
        container = await build_container(
            Settings(
                provider="volcengine",
                volcengine_api_key="not-used-in-test",
                model=model,
                workspace=tmp_path,
                database_url=f"sqlite+aiosqlite:///{(tmp_path / f'{model}.db').as_posix()}",
            )
        )
        try:
            runtime = container.runtime
            assert runtime._options.model_context_window_tokens == expected_window
            assert runtime._options.max_output_tokens_per_call == expected_output
            assert isinstance(runtime._provider, ModelGateway)
            assert runtime._provider._options.timeout_seconds == 120.0
            compactor = runtime._context_compactor
            assert isinstance(compactor, LLMContextCompactor)
            assert compactor._max_output_tokens == expected_output // 4
        finally:
            await container.close()
