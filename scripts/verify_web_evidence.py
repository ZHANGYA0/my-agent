"""Probe a production Web-evidence tool without asking an LLM or using an answer key."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from my_agent.composition.settings import Settings
from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.adapters.exa_contents import ExaContentsClient
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.protocol import ToolExecutionContext


def source_hashes() -> dict[str, str]:
    return {
        name: hashlib.sha256(Path(name).read_bytes()).hexdigest()
        for name in (
            "src/my_agent/tools/adapters/chromium_interaction.py",
            "src/my_agent/tools/adapters/exa_contents.py",
        )
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("images", "media", "page"))
    parser.add_argument("url")
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=0)
    args = parser.parse_args()
    workspace = args.output_directory.resolve()
    workspace.mkdir(parents=True, exist_ok=False)
    settings = Settings()
    context = ToolExecutionContext(run_id=uuid4(), workspace=workspace)
    record: dict[str, object] = {
        "kind": args.kind,
        "url": args.url,
        "started_at": datetime.now(UTC).isoformat(),
        "llm_called": False,
        "answer_key_used": False,
        "source_sha256": await asyncio.to_thread(source_hashes),
    }
    try:
        if args.kind == "images":
            if settings.exa_api_key is None:
                raise RuntimeError("Exa key is not configured.")
            tool = ExaContentsTool(
                ExaContentsClient(settings.exa_api_key.get_secret_value(), allowed_domains=("*",))
            )
            result = await tool.execute(
                {
                    "url": args.url,
                    "mode": "text",
                    "include_images": True,
                },
                context,
            )
        else:
            browser = settings.browser_executable or shutil.which("chrome")
            if browser is None:
                for candidate in (
                    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                ):
                    if candidate.is_file():
                        browser = str(candidate)
                        break
            node = shutil.which("node")
            if browser is None or node is None:
                raise RuntimeError("Browser and Node runtime are required.")
            media_tool = BrowserInteractTool(
                SandboxedChromiumInteraction(
                    LocalProcessSandbox(workspace), browser, node, allowed_domains=("*",)
                )
            )
            arguments = {
                "url": args.url,
                "steps": [
                    {"action": "wait", "wait_ms": 5000},
                    *(
                        [{"action": "seek", "selector": "video", "time_seconds": args.seconds}]
                        if args.kind == "media"
                        else []
                    ),
                    {"action": "screenshot", "destination": "frame.png"},
                ],
                "timeout_seconds": 60,
            }
            record["arguments"] = arguments
            result = await media_tool.execute(arguments, context)
        record.update(status="success", result=result)
    except (RuntimeError, TimeoutError, ValueError, PermissionError) as error:
        record.update(status="failed", error_type=type(error).__name__, error=str(error))
    record["finished_at"] = datetime.now(UTC).isoformat()
    destination = workspace / "probe.json"
    destination.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": record["status"], "record": str(destination)}))


if __name__ == "__main__":
    asyncio.run(main())
