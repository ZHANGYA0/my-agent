from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.domain.models import RiskLevel
from my_agent.tools.builtin.calculate import CalculateTool
from my_agent.tools.protocol import ToolExecutionContext


async def test_calculate_handles_bounded_arithmetic_without_command_approval(
    tmp_path: Path,
) -> None:
    tool = CalculateTool()
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)

    assert tool.spec.risk_level == RiskLevel.R0_READ_ONLY
    assert tool.spec.resource_scopes == []
    distance_result = await tool.execute(
        {"expression": "round(356400*(2*3600+60+9)/42.195/1000)*1000"}, context
    )
    assert distance_result["result"].endswith("000")
    assert (await tool.execute({"expression": "min(3, 5) + abs(-2)"}, context))[
        "result"
    ] == "5"


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('whoami')",
        "open('secret.txt').read()",
        "[x for x in range(4)]",
        "2 ** 1000",
        "1 / 0",
        "True + 1",
        "1; 2",
    ],
)
async def test_calculate_rejects_code_and_unbounded_work(
    tmp_path: Path, expression: str
) -> None:
    with pytest.raises(ValueError):
        await CalculateTool().execute(
            {"expression": expression},
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
