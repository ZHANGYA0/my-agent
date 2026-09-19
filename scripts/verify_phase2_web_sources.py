"""Verify Phase 2 Web search, reading, citation, and download with real DeepSeek."""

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


class _SearchFixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/search":
            source_url = f"http://{self.headers['Host']}/source"
            self._respond(
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                json.dumps(
                    {
                        "results": [
                            {
                                "title": "Controlled Phase 2 source",
                                "url": source_url,
                                "content": "Approved record for PHASE2-SEARCH-731",
                            }
                        ]
                    }
                ),
            )
            return
        if path == "/source":
            self._respond(
                HTTPStatus.OK,
                "text/plain; charset=utf-8",
                "PHASE2-SEARCH-731 is approved. Verification token: SOURCE-VERIFIED-731.",
            )
            return
        self._respond(HTTPStatus.NOT_FOUND, "text/plain", "not found")

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def _respond(self, status: HTTPStatus, content_type: str, body: str) -> None:
        encoded = body.encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class ControlledSearchFixture(AbstractContextManager[str]):
    def __init__(self) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _SearchFixtureHandler)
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


async def _approve_until_terminal(
    client: AsyncClient, view: dict[str, Any]
) -> tuple[dict[str, Any], int]:
    approvals = 0
    approval_event_type = "tool.approval_required"
    while cast(dict[str, Any], view["state"])["status"] == "paused":
        events = cast(list[dict[str, Any]], view["events"])
        required = next(event for event in reversed(events) if event["type"] == approval_event_type)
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
        if approvals > 8:
            raise RuntimeError("Web verification exceeded its approval bound.")
    return view, approvals


async def verify(output_directory: Path, base_url: str) -> bool:
    await asyncio.to_thread(output_directory.mkdir, parents=True, exist_ok=False)
    settings = Settings(
        provider="deepseek",
        workspace=output_directory / "runtime",
        database_url=(
            f"sqlite+aiosqlite:///{(output_directory / 'runtime' / 'events.db').as_posix()}"
        ),
        web_search_endpoint=f"{base_url}/search",
        allow_private_network_tools=True,
        network_allowed_domains=["127.0.0.1"],
        telemetry_enabled=False,
        max_turns=10,
    )
    app = create_app(settings)
    source_url = f"{base_url}/source"
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            start_response = await client.post(
                "/v1/runs",
                json={
                    "input": (
                        "Use web_search to find PHASE2-SEARCH-731. Open the matching result with "
                        "web_fetch, then save the same URL with web_download to "
                        "downloads/evidence.txt. Cite the exact URL and end with "
                        "SOURCE-VERIFIED-731. Do not guess the URL."
                    )
                },
                timeout=180,
            )
            start_response.raise_for_status()
            view, approvals = await _approve_until_terminal(
                client, cast(dict[str, Any], start_response.json())
            )
            state = cast(dict[str, Any], view["state"])
            events = cast(list[dict[str, Any]], view["events"])
            conversation_id = str(state["conversation_id"])
            sources_response = await client.get(f"/v1/conversations/{conversation_id}/sources")
            sources_response.raise_for_status()
            sources = cast(list[dict[str, Any]], sources_response.json())
            event_types = [str(event["type"]) for event in events]
            output = str(state.get("output", ""))
            downloaded = output_directory / "runtime" / "downloads" / "evidence.txt"
            result = {
                "schema_version": 1,
                "verified_at": datetime.now(UTC).isoformat(),
                "provider": "deepseek",
                "model": settings.resolved_model,
                "conversation_id": conversation_id,
                "run_id": str(state["run_id"]),
                "approval_count": approvals,
                "completed": state.get("status") == "completed",
                "search_recorded": EventType.SOURCE_DISCOVERED.value in event_types,
                "read_recorded": event_types.count(EventType.SOURCE_READ.value) >= 2,
                "artifact_recorded": EventType.ARTIFACT_CREATED.value in event_types,
                "citation_passed": source_url in output,
                "answer_passed": "SOURCE-VERIFIED-731" in output,
                "download_passed": (
                    downloaded.is_file()
                    and downloaded.read_text(encoding="utf-8").startswith("PHASE2-SEARCH-731")
                ),
                "source_view_passed": (
                    len(sources) == 1
                    and sources[0].get("url") == source_url
                    and sources[0].get("status") == "read"
                ),
            }
            result["passed"] = all(
                bool(result[field])
                for field in (
                    "completed",
                    "search_recorded",
                    "read_recorded",
                    "artifact_recorded",
                    "citation_passed",
                    "answer_passed",
                    "download_passed",
                    "source_view_passed",
                )
            )
            (output_directory / "verification.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(json.dumps(result, ensure_ascii=False))
            return bool(result["passed"])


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
        else PROJECT_ROOT / "workspace" / "phase2-web-sources" / timestamp
    )
    with ControlledSearchFixture() as base_url:
        passed = asyncio.run(verify(output_directory, base_url))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
