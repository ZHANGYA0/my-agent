"""Read-only media diagnostics using production browser code with safe instrumentation.

No model, credentials, request headers, URL queries, or response bodies are logged.
The instrumentation never relaxes frame verification or network boundaries.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.builtin.browser_interact import BrowserInteractTool
from my_agent.tools.protocol import ToolExecutionContext

NETWORK_INSTRUMENT = """
      if(message.method==='Network.responseReceived') {
        const r=message.params.response;
        const relevant=message.params.type==='Document' || message.params.type==='Media'
          || /(?:json|audio|video)/i.test(r.mimeType)
          || new URL(r.url).hostname.endsWith('.googlevideo.com');
        if(relevant && diagnosticNetwork.length<100) diagnosticNetwork.push({
          kind:'response',host:new URL(r.url).hostname,
          status:r.status,mime:r.mimeType,type:message.params.type});
      }
      if(message.method==='Network.loadingFailed' && diagnosticNetwork.length<100) {
        diagnosticNetwork.push({kind:'failure',type:message.params.type,
          blocked:message.params.blockedReason ?? null,
          error:/^net::ERR_[A-Z_]+$/.test(message.params.errorText)?message.params.errorText:'unknown'});
      }
"""


class InstrumentedSandbox(LocalProcessSandbox):
    def __init__(self, workspace: Path, seek_timeout_ms: int) -> None:
        super().__init__(workspace)
        self.seek_timeout_ms = seek_timeout_ms
        self.network: list[object] = []
        self.media_state: dict[str, object] = {}

    async def execute(self, request: CommandRequest) -> CommandResult:
        script = request.stdin or ""
        replacements = {
            "const sleep = (ms)": "const diagnosticNetwork=[];\nconst sleep = (ms)",
            "if (message.method !== 'Fetch.requestPaused') return;": (
                NETWORK_INSTRUMENT + "\nif (message.method !== 'Fetch.requestPaused') return;"
            ),
            "await page.send('Page.enable');": (
                "await page.send('Network.enable');\nawait page.send('Page.enable');"
            ),
            "15000,'MEDIA_SEEK_TIMEOUT'": f"{self.seek_timeout_ms},'MEDIA_SEEK_TIMEOUT'",
            "seekable_end:el.seekable.length?el.seekable.end(el.seekable.length-1):0}": (
                "seekable_end:el.seekable.length?el.seekable.end(el.seekable.length-1):0,"
                "element_connected:Number(el.isConnected),"
                "element_is_current:Number(document.querySelector(${selector})===el)}"
            ),
            "media_state:error.mediaState}": (
                "media_state:error.mediaState,diagnostic_network:diagnosticNetwork}"
            ),
            "media_observations:mediaObservations }": (
                "media_observations:mediaObservations,diagnostic_network:diagnosticNetwork }"
            ),
            "throw new Error('MEDIA_POSITION_MISMATCH');\n            observation.actual_seconds": (
                "{const error=new Error('MEDIA_POSITION_MISMATCH');"
                "error.mediaState={requested_seconds:observation.requested_seconds,"
                "actual_seconds:state?.time,ready_state:state?.ready,"
                "paused:state?.paused?1:0,seeking:state?.seeking?1:0};throw error;}\n"
                "            observation.actual_seconds"
            ),
        }
        for old, new in replacements.items():
            if script.count(old) != 1:
                raise ValueError("Production browser instrumentation anchor changed.")
            script = script.replace(old, new)
        result = await super().execute(request.model_copy(update={"stdin": script}))
        payload = json.loads(result.stdout)
        self.network = payload.pop("diagnostic_network", [])
        self.media_state = payload.get("media_state") or {}
        return result.model_copy(update={"stdout": json.dumps(payload)})


async def run(args: argparse.Namespace) -> None:
    directory = args.output_directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    browser = next((str(path) for path in (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ) if path.is_file()), None)
    node = shutil.which("node")
    if browser is None or node is None:
        raise RuntimeError("Browser and Node required.")
    sandbox = InstrumentedSandbox(directory, args.seek_timeout_ms)
    tool = BrowserInteractTool(SandboxedChromiumInteraction(
        sandbox, browser, node, allowed_domains=("*",),
    ))
    arguments = {
        "url": args.url, "timeout_seconds": 90,
        "steps": [
            {"action": "wait", "wait_ms": 5000},
            {"action": "seek", "selector": "video", "time_seconds": args.seconds,
             "wait_ms": args.after_seek_wait_ms},
            {"action": "screenshot", "destination": "frame.png"},
        ],
    }
    record: dict[str, object] = {
        "created_at": datetime.now(UTC).isoformat(), "diagnostic_only": True,
        "model_called": False, "arguments": arguments,
        "seek_timeout_ms": args.seek_timeout_ms,
        "production_source_sha256": hashlib.sha256(await asyncio.to_thread(Path(
            "src/my_agent/tools/adapters/chromium_interaction.py"
        ).read_bytes)).hexdigest(),
        "probe_source_sha256": hashlib.sha256(
            await asyncio.to_thread(Path(__file__).read_bytes)
        ).hexdigest(),
    }
    (directory / "plan.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    try:
        result = await tool.execute(arguments, ToolExecutionContext(
            run_id=uuid4(), workspace=directory,
        ))
        # Full rendered HTML is not needed to diagnose media buffering.
        record.update(status="success", observations=result.get("media_observations"),
                      screenshot=result.get("path"))
    except (RuntimeError, TimeoutError, ValueError, PermissionError) as error:
        record.update(status="failed", error_type=type(error).__name__, error=str(error))
    record["network"] = sandbox.network
    record["media_state"] = sandbox.media_state
    record["finished_at"] = datetime.now(UTC).isoformat()
    (directory / "result.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(json.dumps({"status": record["status"], "directory": str(directory)}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--seek-timeout-ms", type=int, choices=(15000, 30000), default=15000)
    parser.add_argument("--after-seek-wait-ms", type=int, choices=(0, 500), default=500)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
