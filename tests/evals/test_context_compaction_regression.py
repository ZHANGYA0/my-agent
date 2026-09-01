from __future__ import annotations

import json
from pathlib import Path

from my_agent.context.evaluation import CompactionRegressionCase, measure_compaction


def test_context_compaction_regression_retains_facts_and_instructions() -> None:
    path = Path(__file__).with_name("context_compaction_cases.json")
    raw_cases = json.loads(path.read_text(encoding="utf-8"))
    cases = [CompactionRegressionCase.model_validate(item) for item in raw_cases]

    metrics = measure_compaction(cases)

    assert metrics.cases == 3
    assert metrics.fact_retention == 1.0
    assert metrics.instruction_retention == 1.0
