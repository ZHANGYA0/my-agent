from __future__ import annotations

from pathlib import Path

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.context.compactor import LLMContextCompactor
from my_agent.domain.models import ModelInputItem, RunBudget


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
