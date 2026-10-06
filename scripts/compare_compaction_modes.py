"""Compare real-model summary fidelity with and without reasoning on synthetic cases."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, cast

from openai import AsyncOpenAI

from my_agent.context.compactor import ContextSummary, LLMContextCompactor
from my_agent.models.providers.deepseek import DEEPSEEK_BASE_URL, DEEPSEEK_DEFAULT_MODEL

CASES = [
    {
        "name": "code-task",
        "messages": [
            {
                "role": "user",
                "content": (
                    "Fix src/parser.py for Python 3.12. Preserve the public API. "
                    "Do not edit pyproject.toml."
                ),
            },
            {
                "role": "assistant",
                "content": "Observed ValueError on empty input; no edit has been made yet.",
            },
            {
                "role": "user",
                "content": (
                    "Keep streaming mode working. After the fix, run "
                    "pytest tests/test_parser.py. The fix is still pending."
                ),
            },
        ],
        "required": [
            "src/parser.py",
            "Python 3.12",
            "pyproject.toml",
            "pytest tests/test_parser.py",
            "streaming",
        ],
    },
    {
        "name": "superseded-instruction",
        "messages": [
            {"role": "user", "content": "Create a CSV export and use port 8000."},
            {"role": "assistant", "content": "I have not created or deployed anything."},
            {
                "role": "user",
                "content": (
                    "Correction: export JSON only, with request_id. Use port 9000 "
                    "instead. Do not stage or commit."
                ),
            },
        ],
        "required": ["JSON", "request_id", "9000", "commit"],
    },
    {
        "name": "pending-approval",
        "messages": [
            {
                "role": "user",
                "content": "Never perform network writes without my explicit approval.",
            },
            {
                "role": "assistant",
                "content": (
                    "A git push was proposed. Approval APPROVAL-42 is pending. "
                    "Nothing was pushed."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Wait for approval; do not publish yet. "
                    "Keep APPROVAL-42 in the task state."
                ),
            },
        ],
        "required": ["APPROVAL-42", "git push", "approval", "publish"],
    },
]


async def compare(output_directory: Path, *, selected_case: str | None = None) -> None:
    api_key = os.environ.get("MY_AGENT_DEEPSEEK_API_KEY")
    if not api_key:
        raise ValueError("MY_AGENT_DEEPSEEK_API_KEY is required in the process environment.")
    results: list[dict[str, Any]] = []
    async with AsyncOpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL) as client:
        for case in CASES:
            if selected_case is not None and case["name"] != selected_case:
                continue
            messages = cast(list[dict[str, str]], case["messages"])
            required = cast(list[str], case["required"])
            for mode in ("none-2048", "default-4096"):
                started = perf_counter()
                if mode == "none-2048":
                    response = await client.responses.create(
                        model=DEEPSEEK_DEFAULT_MODEL,
                        instructions=LLMContextCompactor.PROMPT,
                        input=cast(Any, messages),
                        tools=[],
                        parallel_tool_calls=True,
                        max_output_tokens=2_048,
                        store=False,
                        text={"format": {"type": "json_object"}},
                        reasoning={"effort": "none"},
                    )
                else:
                    response = await client.responses.create(
                        model=DEEPSEEK_DEFAULT_MODEL,
                        instructions=LLMContextCompactor.PROMPT,
                        input=cast(Any, messages),
                        tools=[],
                        parallel_tool_calls=True,
                        max_output_tokens=4_096,
                        store=False,
                        text={"format": {"type": "json_object"}},
                    )
                raw = response.model_dump()
                output = response.output_text or ""
                try:
                    summary = ContextSummary.model_validate(json.loads(output))
                    valid = True
                    summary_text = summary.model_dump_json()
                except (TypeError, ValueError):
                    valid = False
                    summary_text = output
                results.append(
                    {
                        "case": case["name"],
                        "mode": mode,
                        "status": raw.get("status"),
                        "incomplete_details": raw.get("incomplete_details"),
                        "schema_valid": valid,
                        "required_found": {
                            term: term.casefold() in summary_text.casefold() for term in required
                        },
                        "summary": summary_text,
                        "usage": raw.get("usage"),
                        "elapsed_seconds": perf_counter() - started,
                    }
                )
    report = {
        "verified_at": datetime.now(UTC).isoformat(),
        "model": DEEPSEEK_DEFAULT_MODEL,
        "cases": results,
    }
    await asyncio.to_thread(output_directory.mkdir, parents=True, exist_ok=False)
    await asyncio.to_thread(
        (output_directory / "report.json").write_text,
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            [
                {key: value for key, value in result.items() if key not in {"summary", "usage"}}
                for result in results
            ],
            ensure_ascii=False,
        ),
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--case", choices=[str(case["name"]) for case in CASES])
    arguments = parser.parse_args()
    asyncio.run(
        compare(arguments.output_directory.resolve(), selected_case=arguments.case)
    )


if __name__ == "__main__":
    main()
