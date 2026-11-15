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
from typing import Any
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
    def __init__(
        self,
        workspace: Path,
        seek_timeout_ms: int,
        *,
        warm_start: bool = False,
        play_during_seek: bool = False,
        player_seek_selector: str | None = None,
        skip_prime: bool = False,
    ) -> None:
        super().__init__(workspace)
        self.seek_timeout_ms = seek_timeout_ms
        self.warm_start = warm_start
        self.play_during_seek = play_during_seek
        self.player_seek_selector = player_seek_selector
        self.skip_prime = skip_prime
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
            "media_state:error.mediaState,": (
                "media_state:error.mediaState,diagnostic_network:diagnosticNetwork,"
            ),
            "media_observations:mediaObservations }": (
                "media_observations:mediaObservations,diagnostic_network:diagnosticNetwork }"
            ),
            (
                "throw new Error('MEDIA_POSITION_MISMATCH');\n"
                "            if (state.visibleSamples<5)"
            ): (
                "{const error=new Error('MEDIA_POSITION_MISMATCH');"
                "error.mediaState={requested_seconds:observation.requested_seconds,"
                "actual_seconds:state?.time,ready_state:state?.ready,"
                "paused:state?.paused?1:0,seeking:state?.seeking?1:0};throw error;}\n"
                "            if (state.visibleSamples<5)"
            ),
        }
        for old, new in replacements.items():
            if script.count(old) != 1:
                raise ValueError("Production browser instrumentation anchor changed.")
            script = script.replace(old, new)
        if self.warm_start:
            anchor = "          el.pause();\n          // A video frame covers"
            if script.count(anchor) != 1:
                raise ValueError("Production browser warm-start anchor changed.")
            script = script.replace(
                anchor,
                """          if(el.readyState<2){
            let warmTimer;
            try {
              await Promise.race([el.play(),new Promise((_,reject)=>{
                warmTimer=setTimeout(()=>reject(new Error('MEDIA_PLAY_FAILED')),10000);
              })]);
              await waitFor(()=>el.readyState>=2,10000,'MEDIA_PLAY_FAILED');
            } finally {clearTimeout(warmTimer);el.pause();}
          }
          el.pause();
          // A video frame covers""",
            )
        if self.play_during_seek:
            anchor = "              el.currentTime=position;"
            if script.count(anchor) != 1:
                raise ValueError("Production browser play-during-seek anchor changed.")
            script = script.replace(
                anchor,
                """              el.currentTime=position;
              if(el.readyState<2 || el.seeking){
                let playTimer;
                try {
                  await Promise.race([el.play(),new Promise((_,reject)=>{
                    playTimer=setTimeout(()=>reject(new Error('MEDIA_PLAY_FAILED')),10000);
                  })]);
                } finally {clearTimeout(playTimer);el.pause();}
                el.currentTime=position;
              }""",
            )
        if self.player_seek_selector:
            anchor = "              el.currentTime=position;"
            if script.count(anchor) != 1:
                raise ValueError("Production browser player-seek anchor changed.")
            script = script.replace(
                anchor,
                (
                    "              const controlledPlayer=document.querySelector("
                    + json.dumps(self.player_seek_selector)
                    + ");\n"
                    "              if(typeof controlledPlayer?.seekTo!=='function') "
                    "throw new Error('MEDIA_NOT_FOUND');\n"
                    "              controlledPlayer.seekTo(position,true);"
                ),
            )
        if self.skip_prime:
            anchor = "          await seekFrame(Math.min(${seconds}+1,el.duration-0.000001));"
            if script.count(anchor) != 1:
                raise ValueError("Production browser priming-seek anchor changed.")
            script = script.replace(anchor, "          // Diagnostic: no preliminary seek.")
        anchor = "        if (observation.error_code) {"
        if script.count(anchor) != 1:
            raise ValueError("Production browser failure-state anchor changed.")
        script = script.replace(
            anchor,
            """        if (observation.error_code) {
          try {
            observation.media_state.public_player=await evaluate(page, `(() => {
              const player=document.querySelector('#movie_player');
              const video=document.querySelector('video');
              return {
                player_state:typeof player?.getPlayerState==='function'
                  ?player.getPlayerState():null,
                playability_status:typeof player?.getPlayerResponse==='function'
                  ?player.getPlayerResponse()?.playabilityStatus?.status:null,
                visible_error:document.querySelector('.ytp-error-content-wrap')?.innerText?.slice(0,1000)??null,
                buffered_ranges:video?Array.from({length:Math.min(video.buffered.length,8)},(_,i)=>
                  [video.buffered.start(i),video.buffered.end(i)]):[],
                video_element_count:document.querySelectorAll('video').length
              };
            })()`);
            const failedShot=await page.send('Page.captureScreenshot',
              {format:'png',fromSurface:true,captureBeyondViewport:false});
            await writeFile(config.screenshotDestination+'.failed.png',
              Buffer.from(failedShot.data,'base64'));
          } catch(diagnosticError) {observation.media_state.failure_snapshot_unavailable=1;}
""",
        )
        result = await super().execute(request.model_copy(update={"stdin": script}))
        payload = json.loads(result.stdout)
        self.network = payload.pop("diagnostic_network", [])
        self.media_state = payload.get("media_state") or {}
        return result.model_copy(update={"stdout": json.dumps(payload)})


async def run(args: argparse.Namespace) -> None:
    directory = args.output_directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    browser = next(
        (
            str(path)
            for path in (
                Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            )
            if path.is_file()
        ),
        None,
    )
    node = shutil.which("node")
    if browser is None or node is None:
        raise RuntimeError("Browser and Node required.")
    sandbox = InstrumentedSandbox(
        directory,
        args.seek_timeout_ms,
        warm_start=args.warm_start,
        play_during_seek=args.play_during_seek,
        player_seek_selector=args.player_seek_selector,
        skip_prime=args.skip_prime,
    )
    tool = BrowserInteractTool(
        SandboxedChromiumInteraction(
            sandbox,
            browser,
            node,
            allowed_domains=("*",),
        )
    )
    arguments: dict[str, Any] = {
        "url": args.url,
        "timeout_seconds": 90,
        "steps": [
            {"action": "wait", "wait_ms": 5000},
            {
                "action": "seek",
                "selector": "video",
                "time_seconds": args.seconds,
                "wait_ms": args.after_seek_wait_ms,
            },
            {"action": "screenshot", "destination": "frame.png"},
        ],
    }
    if args.play_selector:
        arguments["steps"].insert(
            1,
            {
                "action": "click",
                "selector": args.play_selector,
                "wait_ms": 1000,
            },
        )
    record: dict[str, object] = {
        "created_at": datetime.now(UTC).isoformat(),
        "diagnostic_only": True,
        "model_called": False,
        "arguments": arguments,
        "seek_timeout_ms": args.seek_timeout_ms,
        "diagnostic_warm_start": args.warm_start,
        "diagnostic_play_during_seek": args.play_during_seek,
        "diagnostic_player_seek_selector": args.player_seek_selector,
        "diagnostic_skip_prime": args.skip_prime,
        "production_source_sha256": hashlib.sha256(
            await asyncio.to_thread(
                Path("src/my_agent/tools/adapters/chromium_interaction.py").read_bytes
            )
        ).hexdigest(),
        "probe_source_sha256": hashlib.sha256(
            await asyncio.to_thread(Path(__file__).read_bytes)
        ).hexdigest(),
    }
    (directory / "plan.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    try:
        result = await tool.execute(
            arguments,
            ToolExecutionContext(
                run_id=uuid4(),
                workspace=directory,
            ),
        )
        # Full rendered HTML is not needed to diagnose media buffering.
        record.update(
            status="success",
            observations=result.get("media_observations"),
            screenshot=result.get("path"),
        )
    except (RuntimeError, TimeoutError, ValueError, PermissionError) as error:
        record.update(status="failed", error_type=type(error).__name__, error=str(error))
    record["network"] = sandbox.network
    record["media_state"] = sandbox.media_state
    if (directory / "frame.png.failed.png").is_file():
        record["failure_page_screenshot"] = "frame.png.failed.png"
    record["finished_at"] = datetime.now(UTC).isoformat()
    (directory / "result.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"status": record["status"], "directory": str(directory)}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--seek-timeout-ms", type=int, choices=(15000, 30000), default=15000)
    parser.add_argument("--after-seek-wait-ms", type=int, choices=(0, 500), default=500)
    parser.add_argument(
        "--warm-start",
        action="store_true",
        help="Diagnostic only: play until initial decoded data before pausing.",
    )
    parser.add_argument(
        "--play-during-seek",
        action="store_true",
        help="Diagnostic only: resume decoding while a target seek is pending.",
    )
    parser.add_argument("--play-selector", help="Click the public player's play control first.")
    parser.add_argument(
        "--player-seek-selector", help="Diagnostic only: use an exposed player seekTo method."
    )
    parser.add_argument(
        "--skip-prime",
        action="store_true",
        help="Diagnostic only: request the target before any preliminary seek.",
    )
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
