from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings


def _receive(websocket: Any, request_id: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    while True:
        frame: dict[str, Any] = websocket.receive_json()
        if frame["request_id"] != request_id:
            continue
        frames.append(frame)
        if frame["type"] in {"operation.completed", "error"}:
            return frames


def _events(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [frame["event"] for frame in frames if frame["type"] == "event"]


def test_versioned_websocket_cases(tmp_path: Path) -> None:
    case_path = Path(__file__).with_name("phase1_websocket_cases.json")
    cases: list[dict[str, Any]] = json.loads(case_path.read_text(encoding="utf-8"))
    application = create_app(
        Settings(
            provider="demo",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'ws-eval.db').as_posix()}",
            workspace=tmp_path,
            model="model-a",
        )
    )

    with TestClient(application) as client, client.websocket_connect("/v1/ws") as ws:
        ws.send_json({"request_id": "start", "action": "start", "input": "first"})
        start_frames = _receive(ws, "start")
        start_events = _events(start_frames)
        conversation_id = start_events[0]["conversation_id"]
        source_run_id = start_events[0]["run_id"]

        ws.send_json(
            {"request_id": "retry", "action": "retry", "run_id": source_run_id}
        )
        retry_frames = _receive(ws, "retry")
        retry_events = _events(retry_frames)
        retry_run_id = retry_events[0]["run_id"]

        ws.send_json(
            {
                "request_id": "undo",
                "action": "undo",
                "conversation_id": conversation_id,
            }
        )
        undo_frames = _receive(ws, "undo")

        ws.send_json(
            {
                "request_id": "follow",
                "action": "follow_up",
                "conversation_id": conversation_id,
                "input": "second",
                "model": "model-b",
            }
        )
        follow_frames = _receive(ws, "follow")
        follow_events = _events(follow_frames)
        conversation = client.get(f"/v1/conversations/{conversation_id}").json()[
            "conversation"
        ]

    results = {
        "event_envelope": bool(start_events)
        and all(frame["request_id"] == "start" for frame in start_frames)
        and start_frames[-1]["type"] == "operation.completed"
        and start_events[0]["type"] == "run.started"
        and start_events[-1]["type"] == "run.completed",
        "control_round_trip": any(
            event["type"] == "run.retry_started" for event in retry_events
        )
        and any(
            event["type"] == "conversation.undo_applied"
            for event in _events(undo_frames)
        )
        and conversation["undone_run_ids"] == [retry_run_id],
        "model_switch": start_events[0]["payload"]["model"] == "model-a"
        and follow_events[0]["payload"]["model"] == "model-b"
        and follow_events[0]["run_id"] != source_run_id,
    }
    assert len({case["task_id"] for case in cases}) == len(cases)
    assert all(case["schema_version"] == 1 for case in cases)
    assert all(case["success_conditions"] for case in cases)
    assert all(results[case["scenario"]] for case in cases)
