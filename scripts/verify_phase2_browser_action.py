"""Verify approved form submission and download with real DeepSeek and headless Chrome."""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, cast

from httpx import ASGITransport, AsyncClient

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _BrowserFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/form":
            self._respond(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                (
                    b"<html><head><title>Controlled form</title></head><body>"
                    b"<form id='form' action='/submitted' method='get'>"
                    b"<label>Code <input id='code' name='code'></label>"
                    b"<button id='submit' type='submit'>Submit</button></form></body></html>"
                ),
            )
            return
        if self.path == "/submitted?code=ORCHID-551":
            self._respond(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                (
                    b"<html><head><title>Confirmed</title></head><body>"
                    b"<p>SUBMITTED-551</p><a id='download' href='/confirmation.txt' "
                    b"download='confirmation.txt'>Download confirmation</a></body></html>"
                ),
            )
            return
        if self.path == "/confirmation.txt":
            self._respond(
                HTTPStatus.OK,
                "text/plain; charset=utf-8",
                b"BROWSER-ACTION-CONFIRMED-551",
                disposition="attachment; filename=confirmation.txt",
            )
            return
        self._respond(HTTPStatus.NOT_FOUND, "text/plain", b"not found")

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def _respond(
        self,
        status: HTTPStatus,
        content_type: str,
        content: bytes,
        *,
        disposition: str | None = None,
    ) -> None:
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        if disposition is not None:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        self.wfile.write(content)


class ControlledBrowserFixture(AbstractContextManager[str]):
    def __init__(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _BrowserFixtureHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> str:
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_port}"

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        del exc_type, exc_value, traceback
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        return None


async def verify(output_directory: Path, base_url: str) -> bool:
    await asyncio.to_thread(output_directory.mkdir, parents=True, exist_ok=False)
    settings = Settings(
        provider="deepseek",
        workspace=output_directory / "runtime",
        database_url=(
            f"sqlite+aiosqlite:///{(output_directory / 'runtime' / 'events.db').as_posix()}"
        ),
        allow_private_network_tools=True,
        network_allowed_domains=["127.0.0.1"],
        telemetry_enabled=False,
        max_turns=6,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            response = await client.post(
                "/v1/runs",
                json={
                    "input": (
                        f"Use browser_interact exactly once on {base_url}/form. Fill #code with "
                        "ORCHID-551, submit #form, wait for navigation, then download #download "
                        "to downloads/confirmation.txt. Report SUBMITTED-551 and end with "
                        "BROWSER-ACTION-CONFIRMED-551. Do not use web_fetch or run_command."
                    )
                },
                timeout=180,
            )
            response.raise_for_status()
            view, approvals = await _approve_until_terminal(
                client, cast(dict[str, Any], response.json())
            )
            state = cast(dict[str, Any], view["state"])
            events = cast(list[dict[str, Any]], view["events"])
            completed = [
                event
                for event in events
                if event["type"] == EventType.TOOL_COMPLETED.value
                and cast(dict[str, Any], cast(dict[str, Any], event["payload"])["call"])["name"]
                == "browser_interact"
            ]
            parsed_output: object = (
                json.loads(str(cast(dict[str, Any], completed[-1]["payload"])["output"]))
                if completed
                else {}
            )
            browser_output = (
                cast(dict[str, Any], parsed_output) if isinstance(parsed_output, dict) else {}
            )
            downloaded = output_directory / "runtime" / "downloads" / "confirmation.txt"
            event_types = [str(event["type"]) for event in events]
            checks: dict[str, bool] = {
                "completed": state.get("status") == "completed",
                "approval_passed": approvals == 1,
                "interaction_passed": (
                    len(completed) == 1
                    and browser_output.get("title") == "Confirmed"
                    and "SUBMITTED-551" in str(browser_output.get("html", ""))
                ),
                "answer_passed": all(
                    marker in str(state.get("output", ""))
                    for marker in ("SUBMITTED-551", "BROWSER-ACTION-CONFIRMED-551")
                ),
                "download_passed": (
                    downloaded.is_file()
                    and downloaded.read_text(encoding="utf-8") == "BROWSER-ACTION-CONFIRMED-551"
                ),
                "source_recorded": EventType.SOURCE_READ.value in event_types,
                "artifact_recorded": EventType.ARTIFACT_CREATED.value in event_types,
                "profile_removed": not any(
                    (output_directory / "runtime" / ".my-agent" / "browser-actions").glob("*")
                ),
            }
            result: dict[str, object] = {
                "schema_version": 1,
                "verified_at": datetime.now(UTC).isoformat(),
                "provider": "deepseek",
                "model": settings.resolved_model,
                "conversation_id": str(state["conversation_id"]),
                "run_id": str(state["run_id"]),
                **checks,
                "passed": all(checks.values()),
            }
            (output_directory / "verification.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(json.dumps(result, ensure_ascii=False))
            return bool(result["passed"])


async def _approve_until_terminal(
    client: AsyncClient, view: dict[str, Any]
) -> tuple[dict[str, Any], int]:
    approvals = 0
    while cast(dict[str, Any], view["state"])["status"] == "paused":
        events = cast(list[dict[str, Any]], view["events"])
        required = next(
            event for event in reversed(events) if event["type"] == "tool.approval_required"
        )
        preview = cast(dict[str, Any], cast(dict[str, Any], required["payload"])["preview"])
        response = await client.post(
            f"/v1/runs/{required['run_id']}/resume",
            json={
                "decision": "approve",
                "action_digest": preview["action_digest"],
                "scope": "once",
            },
            timeout=180,
        )
        response.raise_for_status()
        view = cast(dict[str, Any], response.json())
        approvals += 1
        if approvals > 3:
            raise RuntimeError("Browser verification exceeded its approval bound.")
    return view, approvals


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-directory", type=Path)
    return parser.parse_args()


def main() -> None:
    arguments = parse_args()
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    configured = cast(Path | None, arguments.output_directory)
    output_directory = (
        configured.resolve()
        if configured is not None
        else PROJECT_ROOT / "workspace" / "phase2-browser-action" / timestamp
    )
    with ControlledBrowserFixture() as base_url:
        passed = asyncio.run(verify(output_directory, base_url))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
