"""Audit one complete known-URL extraction and local capture, without an LLM."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from my_agent.composition.settings import Settings
from my_agent.domain.models import ToolCall
from my_agent.tools.adapters.exa_contents import ExaContentsClient
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry
from my_agent.tools.results import LocalToolResultStore


class RecordingClient(ExaContentsClient):
    def __init__(self, key: str) -> None:
        super().__init__(key, allowed_domains=("*",))
        self.observations: list[dict[str, object]] = []

    async def extract(self, url: str, **kwargs: Any) -> dict[str, Any]:
        result = await super().extract(url, **kwargs)
        content = str(result["content"])
        self.observations.append(
            {
                "characters": len(content),
                "utf8_bytes": len(content.encode()),
                "sha256": hashlib.sha256(content.encode()).hexdigest(),
                "source": result["source"],
            }
        )
        return result


async def run(args: argparse.Namespace) -> None:
    directory: Path = args.output_directory.resolve()
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    settings = Settings()
    if settings.exa_api_key is None:
        raise RuntimeError("Exa key unavailable.")
    client = RecordingClient(settings.exa_api_key.get_secret_value())
    store = LocalToolResultStore(directory / "artifacts")
    executor = DefaultToolExecutor(
        ToolRegistry([ExaContentsTool(client)]),
        result_store=store,
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=directory)
    plan = {
        "created_at": datetime.now(UTC).isoformat(),
        "diagnostic_only": True,
        "llm_called": False,
        "source_selection": "human_availability_audit",
        "url": args.url,
        "planned_extractions": 1,
        "local_display_pagination_only": True,
        "script_sha256": hashlib.sha256(
            await asyncio.to_thread(Path(__file__).read_bytes)
        ).hexdigest(),
        "adapter_sha256": hashlib.sha256(
            await asyncio.to_thread(
                Path("src/my_agent/tools/adapters/exa_contents.py").read_bytes,
            )
        ).hexdigest(),
    }
    (directory / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    report: dict[str, Any] = {"pages": []}
    try:
        outcome = await executor.execute_with_artifacts(
            ToolCall(
                call_id="whole-extraction",
                name="exa_contents",
                arguments={"url": args.url, "mode": "text"},
            ),
            context,
        )
        envelope = json.loads(outcome.output)
        (directory / "preview.json").write_text(outcome.output, encoding="utf-8")
        if "result_ref" in envelope:
            recovered = bytearray()
            while True:
                chunk = await store.read_text(
                    envelope["result_ref"],
                    run_id=context.run_id,
                    offset_bytes=len(recovered),
                    limit_bytes=65536,
                )
                recovered.extend(
                    base64.b64decode(chunk.content_base64)
                    if chunk.content_base64
                    else chunk.content.encode()
                )
                if not chunk.has_more:
                    break
            page = json.loads(recovered)
        else:
            page = envelope
        (directory / "extraction.json").write_text(
            json.dumps(page, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        report["pages"].append(
            {
                "returned_characters": len(page["content"]),
                "total_characters": page["total_characters"],
                "source_coverage": page["source_coverage"],
                "model_preview_bytes": len(outcome.output.encode()),
                "recoverable": envelope.get("recoverable", False),
                "extraction_may_be_truncated": page["extraction_may_be_truncated"],
                "extraction_limit_characters": page["extraction_limit_characters"],
            }
        )
        report["status"] = "success"
    except Exception as error:
        report.update(
            status="failed",
            error_type=getattr(error, "error_type", type(error).__name__),
            error_summary=getattr(error, "public_summary", "Diagnostic operation failed."),
        )
        # Only fixed local adapter messages are safe to publish; never serialize
        # arbitrary upstream exceptions, headers, response bodies, or API keys.
        safe_reasons = (
            "Exa contents could not extract the requested URL.",
            "Exa contents response exceeded the size limit.",
            "Exa contents request failed.",
            "Exa contents exceeded its time limit.",
            "Exa contents did not return valid JSON.",
            "Exa contents returned no extractable content for the URL.",
        )
        message = str(error)
        for reason in safe_reasons:
            if (
                message == reason
                or message == f"RuntimeError: {reason}"
                or (message == f"TimeoutError: {reason}")
            ):
                report["adapter_reason"] = reason
                break
    report["extractions"] = client.observations
    report["finished_at"] = datetime.now(UTC).isoformat()
    (directory / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "directory": str(directory)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output-directory", type=Path, required=True)
    asyncio.run(run(parser.parse_args()))
