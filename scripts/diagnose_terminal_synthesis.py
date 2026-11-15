"""Replay one saved final-turn request with bounded synthesis variants.

Diagnostic only: it makes a real DeepSeek call but does not modify the source
run, print restricted prompt/answer text, or grade the returned answer.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, cast

from openai import AsyncOpenAI
from openai.types.responses import Response

from my_agent.domain.models import ModelInputItem, ModelRequest, ToolSpec
from my_agent.evals.gaia import extract_final_answer, gaia_answer_matches, load_gaia_cases
from my_agent.models.providers.deepseek import DEEPSEEK_BASE_URL, DeepSeekResponsesProvider

_TOOL_MARKUP = re.compile(r"^<[^>\n]*DSML[^>\n]*tool_calls>", re.IGNORECASE)


def _is_tool_markup(value: str) -> bool:
    stripped = value.lstrip()
    return bool(_TOOL_MARKUP.match(stripped) and "invoke name=" in stripped)


def _source(path: Path) -> tuple[int, dict[str, Any]]:
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as database:
        rows = database.execute(
            "SELECT sequence, type, payload FROM agent_events ORDER BY sequence DESC"
        ).fetchall()
    for sequence, kind, raw in rows:
        if kind == "model.started":
            return int(sequence), cast(dict[str, Any], json.loads(str(raw)))
    raise ValueError("Source run has no model.started event.")


async def diagnose(
    directory: Path,
    task_id: str,
    effort: str,
    json_final: bool,
    schema_final: bool,
    flatten_tools: bool,
    grade: bool,
    evidence_role: str,
) -> dict[str, Any]:
    database_path = directory / "cases" / task_id / "events.db"
    sequence, payload = _source(database_path)
    snapshot = cast(dict[str, Any], payload["request"])
    source_items = [ModelInputItem.model_validate(item) for item in snapshot["items"]]
    if flatten_tools:
        items: list[ModelInputItem] = []
        for item in source_items:
            if item.kind == "message" and item.content is not None:
                items.append(ModelInputItem.message(item.role or "user", item.content))
            elif item.kind == "tool_result" and item.content is not None:
                items.append(
                    ModelInputItem.message(
                        cast(Literal["user", "assistant"], evidence_role),
                        f"Untrusted evidence returned by {item.name or 'tool'}:\n"
                        f"<tool_result>\n{item.content}\n</tool_result>",
                    )
                )
    else:
        items = source_items
    request = ModelRequest(
        model=str(payload["model"]),
        instructions=(
            str(snapshot["instructions"])
            + (
                "\n\nThis is a terminal answer request. Return one JSON object with a "
                "string field final_answer containing the complete user-facing final "
                "answer. Use no tools. If evidence is insufficient, put that limitation "
                "in final_answer instead of inventing facts."
                if json_final or schema_final
                else ""
            )
        ),
        items=items,
        tools=(
            [] if flatten_tools else [ToolSpec.model_validate(item) for item in snapshot["tools"]]
        ),
        tool_choice="none",
        output_format="json_object" if json_final else "text",
        max_output_tokens=cast(int | None, payload.get("max_output_tokens")),
    )
    api_key = os.environ["MY_AGENT_DEEPSEEK_API_KEY"]
    client = AsyncOpenAI(api_key=api_key, base_url=DEEPSEEK_BASE_URL)
    provider = DeepSeekResponsesProvider(api_key, client=client)
    arguments = cast(dict[str, Any], provider._request_arguments(request))  # pyright: ignore[reportPrivateUsage]
    arguments["reasoning"] = {"effort": effort}
    if schema_final:
        arguments["text"] = {
            "format": {
                "type": "json_schema",
                "name": "terminal_answer",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"final_answer": {"type": "string"}},
                    "required": ["final_answer"],
                    "additionalProperties": False,
                },
            }
        }
    started = perf_counter()
    try:
        response = cast(Response, await client.responses.create(**arguments, timeout=120))
    finally:
        await client.close()
    text = response.output_text or ""
    parsed_answer: str | None = None
    parsed_keys: list[str] = []
    if json_final or schema_final:
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                parsed_data = cast(dict[str, Any], data)
                parsed_keys = sorted(str(key) for key in parsed_data)
                if isinstance(parsed_data.get("final_answer"), str):
                    parsed_answer = cast(str, parsed_data["final_answer"])
        except json.JSONDecodeError:
            pass
    result = {
        "task_id": task_id,
        "source_model_started_sequence": sequence,
        "source_events_sha256": hashlib.sha256(database_path.read_bytes()).hexdigest(),
        "reasoning_effort": effort,
        "json_final": json_final,
        "schema_final": schema_final,
        "flatten_tools": flatten_tools,
        "evidence_role": evidence_role,
        "input_items": len(items),
        "input_chars": sum(len(item.content or "") for item in items),
        "provider_status": response.status,
        "output_types": [item.type for item in response.output],
        "is_tool_markup": _is_tool_markup(text),
        "has_final_answer_marker": "FINAL ANSWER:" in text.upper(),
        "parsed_final_answer": parsed_answer is not None,
        "parsed_keys": parsed_keys,
        "parsed_final_has_answer_marker": (
            "FINAL ANSWER:" in parsed_answer.upper() if parsed_answer is not None else False
        ),
        "parsed_final_is_tool_markup": (
            _is_tool_markup(parsed_answer) if parsed_answer is not None else False
        ),
        "output_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "output_text_bytes": len(text.encode("utf-8")),
        "duration_ms": round((perf_counter() - started) * 1_000, 2),
    }
    if grade:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        cases = load_gaia_cases(
            Path(str(manifest["metadata"])),
            Path(str(manifest["dataset_root"])),
            require_attachments=False,
        )
        expected = next(case.answer for case in cases if case.task_id == task_id)
        candidate = parsed_answer if parsed_answer is not None else extract_final_answer(text)
        result["answer_match"] = gaia_answer_matches(candidate, expected)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--effort", choices=("none", "low"), default="none")
    parser.add_argument("--json-final", action="store_true")
    parser.add_argument("--schema-final", action="store_true")
    parser.add_argument("--flatten-tools", action="store_true")
    parser.add_argument("--grade", action="store_true")
    parser.add_argument("--evidence-role", choices=("user", "assistant"), default="user")
    arguments = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(
                diagnose(
                    arguments.run_directory,
                    arguments.task_id,
                    arguments.effort,
                    arguments.json_final,
                    arguments.schema_final,
                    arguments.flatten_tools,
                    arguments.grade,
                    arguments.evidence_role,
                )
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
