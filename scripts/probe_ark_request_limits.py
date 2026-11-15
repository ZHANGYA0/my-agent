"""Replay the first saved request with only its output reservation changed.

No answer keys, new evidence, tool execution, or default configuration changes.
Raw SDK error messages and private reasoning are never saved by this probe.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, cast

from arkruntime import AsyncArk  # pyright: ignore[reportMissingTypeStubs]

from my_agent.domain.models import ModelInputItem, ModelRequest, ToolSpec
from my_agent.models.providers.volcengine import (
    VOLCENGINE_AGENT_PLAN_BASE_URL,
    VolcengineResponsesProvider,
)
from scripts.diagnose_gaia_failure import fingerprint, generate_report


def typed_enums(schema: dict[str, Any]) -> dict[str, Any]:
    """Diagnostic only: equivalent string enum schemas with explicit types."""
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if isinstance(value, dict):
            result[key] = typed_enums(cast(dict[str, Any], value))
        elif isinstance(value, list):
            result[key] = [
                typed_enums(cast(dict[str, Any], item)) if isinstance(item, dict) else item
                for item in cast(list[Any], value)
            ]
        else:
            result[key] = value
    if (
        "type" not in result
        and result.get("enum")
        and all(isinstance(item, str) for item in result["enum"])
    ):
        result["type"] = "string"
    return result


async def run(args: argparse.Namespace) -> None:
    source = args.events.resolve()
    with sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True) as database:
        sequence, raw = database.execute(
            "SELECT sequence,payload FROM agent_events WHERE type='model.started' "
            "ORDER BY sequence LIMIT 1"
        ).fetchone()
    payload: dict[str, Any] = json.loads(raw)
    snapshot = payload["request"]
    request = ModelRequest(
        model=payload["model"],
        instructions=snapshot["instructions"],
        items=[ModelInputItem.model_validate(item) for item in snapshot["items"]],
        tools=[ToolSpec.model_validate(tool) for tool in snapshot["tools"]],
        tool_choice=snapshot["tool_choice"],
        reasoning_effort=payload.get("reasoning_effort"),
        max_output_tokens=payload["max_output_tokens"],
    )
    if args.typed_enums:
        request = request.model_copy(
            update={
                "tools": [
                    tool.model_copy(update={"input_schema": typed_enums(tool.input_schema)})
                    for tool in request.tools
                ]
            }
        )
    directory = args.output_directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    plan = {
        "diagnostic_only": True,
        "source_sequence": sequence,
        "source_events_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_request": request.model_dump(mode="json"),
        "variants": args.max_output_tokens,
        "timeout_seconds": 120,
        "typed_string_enums": args.typed_enums,
        "schema_check": args.schema_check,
        "selected_tool_names": args.tool_name,
        "probe_sha256": hashlib.sha256(
            await asyncio.to_thread(Path(__file__).read_bytes)
        ).hexdigest(),
    }
    (directory / "plan.json").write_text(
        json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    client = AsyncArk(
        api_key=os.environ["MY_AGENT_VOLCENGINE_API_KEY"],
        base_url=VOLCENGINE_AGENT_PLAN_BASE_URL,
        max_retries=0,
    )
    provider = VolcengineResponsesProvider("unused", client=client)
    try:
        if args.schema_check:
            variants: list[tuple[str, list[ToolSpec]]] = [("all", request.tools), ("none", [])]
            variants.extend(
                (tool.name, [tool])
                for tool in request.tools
                if not args.tool_name or tool.name in args.tool_name
            )
            gate = asyncio.Semaphore(2)

            async def check(name: str, tools: list[ToolSpec]) -> None:
                variant = request.model_copy(
                    update={
                        "items": [ModelInputItem.message("user", "Reply only OK.")],
                        "instructions": "Return a short acknowledgement. No tools needed.",
                        "tools": tools,
                        "tool_choice": "auto",
                        "max_output_tokens": 1024,
                    }
                )
                async with gate:
                    report = await generate_report(provider, client, variant, 60)
                report.update(
                    tool_schema_variant=name,
                    request_sha256=fingerprint(variant.model_dump(mode="json")),
                )
                (directory / f"schema-{name}.json").write_text(
                    json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                print(
                    json.dumps({k: v for k, v in report.items() if k != "generated_text"}),
                    flush=True,
                )

            await asyncio.gather(*(check(name, tools) for name, tools in variants))
            return
        for limit in args.max_output_tokens:
            variant = request.model_copy(update={"max_output_tokens": limit})
            report = await generate_report(provider, client, variant, 120)
            report.update(
                max_output_tokens=limit, request_sha256=fingerprint(variant.model_dump(mode="json"))
            )
            (directory / f"{limit}.json").write_text(
                json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(
                json.dumps({k: v for k, v in report.items() if k != "generated_text"}), flush=True
            )
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--max-output-tokens", action="append", type=int, required=True)
    parser.add_argument(
        "--schema-check",
        action="store_true",
        help="Synthetic fixed prompt, vary only provided tool schemas.",
    )
    parser.add_argument("--typed-enums", action="store_true")
    parser.add_argument("--tool-name", action="append", default=[])
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
