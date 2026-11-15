from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelRequest, ModelResponse, RunStatus, ToolCall


class SkillProvider:
    """Deterministic protocol fixture; does not measure real-model skill selection."""

    name = "skill-fixture"

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if request.items[-1].kind == "tool_result":
            return ModelResponse(final_text=request.items[-1].content)
        user = next(i.content for i in reversed(request.items) if i.role == "user")
        if user == "idle":
            return ModelResponse(final_text="idle")
        name = "skill_list" if user == "list" else "skill_read"
        return ModelResponse(
            tool_calls=[
                ToolCall(
                    call_id=uuid4().hex,
                    name=name,
                    arguments={} if name == "skill_list" else {"name": "flow"},
                )
            ]
        )


def prepare(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Settings, SkillProvider]:
    monkeypatch.setattr("my_agent.composition.bootstrap.system_home", lambda: tmp_path / "user")
    provider = SkillProvider()
    monkeypatch.setattr("my_agent.composition.bootstrap.build_provider", lambda *_, **__: provider)
    path = tmp_path / ".agents" / "skills" / "flow" / "SKILL.md"
    path.parent.mkdir(parents=True)
    write(path, "ORIGINAL-BODY")
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        compaction_enabled=False,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}",
    )
    return path, settings, provider


def write(path: Path, body: str) -> None:
    path.write_text(
        f"---\nname: flow\ndescription: Protocol fixture.\n---\n{body}", encoding="utf-8"
    )


async def test_real_loop_loads_body_only_after_tool_and_followup_refreshes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, settings, provider = prepare(tmp_path, monkeypatch)
    container = await build_container(settings)
    try:
        first = await container.service.start("load", model="demo", instructions="")
        assert first.state.status == RunStatus.COMPLETED
        assert "ORIGINAL-BODY" not in provider.requests[0].model_dump_json()
        assert "skill_read" in provider.requests[0].instructions
        completed = next(e for e in first.events if e.type == EventType.TOOL_COMPLETED)
        assert json.loads(completed.payload["output"])["content"] == "ORIGINAL-BODY"
        assert any("ORIGINAL-BODY" in (i.content or "") for i in provider.requests[1].items)
        write(path, "UPDATED-BODY")
        second = await container.service.follow_up(
            first.state.conversation_id,
            "load",
            model="demo",
            instructions="",
        )
        loaded = next(e for e in second.events if e.type == EventType.TOOL_COMPLETED)
        assert json.loads(loaded.payload["output"])["content"] == "UPDATED-BODY"
        assert "UPDATED-BODY" not in second.events[0].payload["instructions"]
        assert (
            first.events[0].payload["instruction_snapshot"]["skills"]["skills"][0]["content"]
            == "ORIGINAL-BODY"
        )
    finally:
        await container.close()


async def test_recovery_after_process_restart_uses_persisted_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, settings, _ = prepare(tmp_path, monkeypatch)
    container = await build_container(settings)
    stream = container.runtime.start("load", model="demo", instructions="")
    started = await anext(stream)
    await stream.aclose()
    await container.close()
    write(path, "CHANGED-AFTER-RESTART")
    reopened = await build_container(settings)
    try:
        events = [e async for e in reopened.runtime.recover(started.run_id)]
        loaded = next(e for e in events if e.type == EventType.TOOL_COMPLETED)
        assert json.loads(loaded.payload["output"])["content"] == "ORIGINAL-BODY"
    finally:
        await reopened.close()


async def test_retry_reuses_catalog_and_isolated_tools_disable_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, settings, _ = prepare(tmp_path, monkeypatch)
    container = await build_container(settings)
    try:
        first = await container.service.start("idle", model="demo", instructions="")
        write(path, "NEW-BODY")
        retried = await container.service.retry(first.state.run_id)
        assert (
            retried.events[0].payload["instruction_snapshot"]
            == first.events[0].payload["instruction_snapshot"]
        )
    finally:
        await container.close()
    isolated = await build_container(settings, isolated_tools=[])
    try:
        assert not {"skill_list", "skill_read"} & {s.name for s in isolated.runtime.tool_specs}
        result = await isolated.service.start("idle", model="demo", instructions="")
        assert "skills" not in result.events[0].payload["instruction_snapshot"]
        assert "skill_read" not in result.events[0].payload["instructions"]
    finally:
        await isolated.close()
