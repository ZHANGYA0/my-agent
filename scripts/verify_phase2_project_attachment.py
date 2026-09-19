"""Verify the Phase 2 project/attachment Web flow with the real DeepSeek provider."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

from httpx import ASGITransport, AsyncClient

from my_agent.apps.api import create_app
from my_agent.composition.bootstrap import ApplicationComponents
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType

PROJECT_ROOT = Path(__file__).resolve().parents[1]


async def verify(output_directory: Path) -> bool:
    await asyncio.to_thread(output_directory.mkdir, parents=True, exist_ok=False)
    settings = Settings(
        provider="deepseek",
        workspace=output_directory / "runtime",
        database_url=(
            f"sqlite+aiosqlite:///{(output_directory / 'runtime' / 'events.db').as_posix()}"
        ),
        telemetry_enabled=False,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            project_response = await client.post(
                "/v1/projects",
                json={
                    "name": "Phase 2 real attachment verification",
                    "instructions": "Use source files exactly and report calculated values.",
                },
            )
            project_response.raise_for_status()
            project = cast(dict[str, object], project_response.json())
            project_id = str(project["project_id"])
            upload_response = await client.post(
                f"/v1/projects/{project_id}/attachments",
                files={
                    "file": (
                        "sales.csv",
                        b"region,product,units\nnorth,alpha,3\nsouth,beta,7\nnorth,gamma,4\n",
                        "text/csv",
                    )
                },
            )
            upload_response.raise_for_status()
            attachment = cast(dict[str, object], upload_response.json())
            run_response = await client.post(
                f"/v1/projects/{project_id}/runs",
                json={
                    "input": (
                        "Read attachments/sales.csv with the file tool. Calculate total units and "
                        "the region with the highest total. End with TOTAL=14 TOP=north."
                    )
                },
                timeout=180,
            )
            run_response.raise_for_status()
            run = cast(dict[str, object], run_response.json())
            state = cast(dict[str, object], run["state"])
            conversation_id = str(state["conversation_id"])
            first_passed = state.get("status") == "completed" and all(
                marker in str(state.get("output", "")) for marker in ("TOTAL=14", "TOP=north")
            )
            follow_response = await client.post(
                f"/v1/conversations/{conversation_id}/messages",
                json={"input": "Recall the calculated total. End with FOLLOWUP_TOTAL=14."},
                timeout=180,
            )
            follow_response.raise_for_status()
            follow = cast(dict[str, object], follow_response.json())
            follow_state = cast(dict[str, object], follow["state"])
            follow_passed = (
                follow_state.get("status") == "completed"
                and "FOLLOWUP_TOTAL=14" in str(follow_state.get("output", ""))
                and follow_state.get("workspace_path") == project.get("workspace_path")
            )
            download_response = await client.get(
                f"/v1/projects/{project_id}/attachments/{attachment['attachment_id']}/content"
            )
            download_passed = (
                download_response.status_code == 200
                and download_response.content.startswith(b"region,product,units")
            )
            container = cast(ApplicationComponents, app.state.container)
            project_events = await container.event_store.load(UUID(project_id))
            event_types = [event.type.value for event in project_events]
            facts_passed = event_types == [
                EventType.PROJECT_CREATED.value,
                EventType.ARTIFACT_CREATED.value,
                EventType.PROJECT_CONVERSATION_LINKED.value,
            ]
            result = {
                "schema_version": 1,
                "verified_at": datetime.now(UTC).isoformat(),
                "provider": "deepseek",
                "model": settings.resolved_model,
                "project_id": project_id,
                "conversation_id": conversation_id,
                "attachment_id": attachment["attachment_id"],
                "first_run_passed": first_passed,
                "follow_up_passed": follow_passed,
                "download_passed": download_passed,
                "project_event_types": event_types,
                "facts_passed": facts_passed,
                "passed": first_passed and follow_passed and download_passed and facts_passed,
            }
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
        else PROJECT_ROOT / "workspace" / "phase2-project-attachment" / timestamp
    )
    raise SystemExit(0 if asyncio.run(verify(output_directory)) else 1)


if __name__ == "__main__":
    main()
