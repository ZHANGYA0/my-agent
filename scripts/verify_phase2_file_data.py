"""Verify Phase 2 file parsing, data output, and Artifact lineage with real DeepSeek."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from httpx import ASGITransport, AsyncClient

from my_agent.apps.api import create_app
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
        max_turns=8,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            project_response = await client.post(
                "/v1/projects",
                json={
                    "name": "Phase 2 file and data verification",
                    "instructions": (
                        "Parse every named source before creating the requested result."
                    ),
                },
            )
            project_response.raise_for_status()
            project = cast(dict[str, Any], project_response.json())
            project_id = str(project["project_id"])
            csv_attachment = await _upload(
                client,
                project_id,
                "sales.csv",
                b"item,amount\nalpha,12\nbeta,30\n",
                "text/csv",
            )
            pdf_attachment = await _upload(
                client,
                project_id,
                "brief.pdf",
                _minimal_pdf("FILE-PDF-824"),
                "application/pdf",
            )
            run_response = await client.post(
                f"/v1/projects/{project_id}/runs",
                json={
                    "input": (
                        "Use inspect_file on attachments/sales.csv and attachments/brief.pdf. "
                        "Then use run_command with the python executable to parse the CSV with "
                        "the standard csv module and print only the amount total. Use that command "
                        "result, not mental arithmetic. Then use write_text_file to create "
                        'result.json as valid JSON with exactly {"total": 42, '
                        '"pdf_token": "FILE-PDF-824"}. Pass both attachment paths in '
                        "source_paths. Finish with FILE-DATA-VERIFIED-824."
                    )
                },
                timeout=180,
            )
            run_response.raise_for_status()
            view, approvals = await _approve_until_terminal(
                client, cast(dict[str, Any], run_response.json())
            )
            state = cast(dict[str, Any], view["state"])
            events = cast(list[dict[str, Any]], view["events"])
            conversation_id = str(state["conversation_id"])
            result_path = settings.workspace / str(project["workspace_path"]) / "result.json"
            parsed_result = (
                json.loads(result_path.read_text(encoding="utf-8"))
                if result_path.is_file()
                else None
            )
            inspect_outputs = [
                json.loads(str(cast(dict[str, Any], event["payload"])["output"]))
                for event in events
                if event["type"] == EventType.TOOL_COMPLETED.value
                and cast(dict[str, Any], cast(dict[str, Any], event["payload"])["call"])["name"]
                == "inspect_file"
            ]
            command_outputs = [
                json.loads(str(cast(dict[str, Any], event["payload"])["output"]))
                for event in events
                if event["type"] == EventType.TOOL_COMPLETED.value
                and cast(dict[str, Any], cast(dict[str, Any], event["payload"])["call"])["name"]
                == "run_command"
            ]
            artifact_event = next(
                (
                    event
                    for event in events
                    if event["type"] == EventType.ARTIFACT_CREATED.value
                    and cast(dict[str, Any], event["payload"]).get("filename") == "result.json"
                ),
                None,
            )
            artifact_payload = (
                cast(dict[str, Any], artifact_event["payload"])
                if artifact_event is not None
                else {}
            )
            expected_sources = {
                str(csv_attachment["artifact_id"]),
                str(pdf_attachment["artifact_id"]),
            }
            actual_sources = {
                str(item["artifact_id"])
                for item in cast(list[dict[str, Any]], artifact_payload.get("derived_from", []))
            }
            artifact_id = str(artifact_event["artifact_id"]) if artifact_event else ""
            preview_response = await client.get(
                f"/v1/conversations/{conversation_id}/artifacts/{artifact_id}/preview"
            )
            preview = (
                cast(dict[str, Any], preview_response.json())
                if preview_response.status_code == 200
                else {}
            )
            csv_inspection = next(
                (item for item in inspect_outputs if item.get("file_type") == "csv"), None
            )
            pdf_inspection = next(
                (item for item in inspect_outputs if item.get("file_type") == "pdf"), None
            )
            checks = {
                "completed": state.get("status") == "completed",
                "answer_passed": "FILE-DATA-VERIFIED-824" in str(state.get("output", "")),
                "csv_parsed": (
                    csv_inspection is not None
                    and cast(dict[str, Any], csv_inspection["metadata"]).get("row_count") == 3
                ),
                "pdf_parsed": (
                    pdf_inspection is not None
                    and "FILE-PDF-824" in str(pdf_inspection.get("content", ""))
                ),
                "sandbox_calculation_passed": (
                    len(command_outputs) == 1
                    and command_outputs[0].get("exit_code") == 0
                    and command_outputs[0].get("stdout", "").strip() == "42"
                ),
                "output_parsed": parsed_result == {"total": 42, "pdf_token": "FILE-PDF-824"},
                "lineage_passed": actual_sources == expected_sources,
                "preview_passed": (
                    preview.get("preview_kind") == "text"
                    and json.loads(str(preview.get("content"))) == parsed_result
                    and {
                        str(item["artifact_id"])
                        for item in cast(
                            list[dict[str, Any]],
                            cast(dict[str, Any], preview.get("metadata", {})).get(
                                "derived_from", []
                            ),
                        )
                    }
                    == expected_sources
                ),
            }
            result = {
                "schema_version": 1,
                "verified_at": datetime.now(UTC).isoformat(),
                "provider": "deepseek",
                "model": settings.resolved_model,
                "project_id": project_id,
                "conversation_id": conversation_id,
                "approval_count": approvals,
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
        if approvals > 4:
            raise RuntimeError("File verification exceeded its approval bound.")
    return view, approvals


async def _upload(
    client: AsyncClient,
    project_id: str,
    filename: str,
    content: bytes,
    media_type: str,
) -> dict[str, Any]:
    response = await client.post(
        f"/v1/projects/{project_id}/attachments",
        files={"file": (filename, content, media_type)},
    )
    response.raise_for_status()
    return cast(dict[str, Any], response.json())


def _minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{number} 0 obj\n".encode())
        content.extend(body)
        content.extend(b"\nendobj\n")
    xref = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    content.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        content.extend(f"{offset:010d} 00000 n \n".encode())
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(content)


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
        else PROJECT_ROOT / "workspace" / "phase2-file-data" / timestamp
    )
    raise SystemExit(0 if asyncio.run(verify(output_directory)) else 1)


if __name__ == "__main__":
    main()
