"""Offline planning contract and real Runtime flows; all model responses are scripted."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from my_agent.application.service import AgentService
from my_agent.context.builder import DefaultContextBuilder
from my_agent.context.planning import (
    PLAN_STATE_HEADER,
    PLAN_VIEW_HEADER,
    current_plan_view,
    project_plan,
)
from my_agent.context.protocol import ContextCompactionResult
from my_agent.context.tokens import HeuristicTokenEstimator
from my_agent.domain.events import EventType
from my_agent.domain.models import ModelInputItem, ModelResponse, RunState, RunStatus, ToolCall
from my_agent.domain.planning import PlanUpdate
from my_agent.policy.default import DefaultPolicyEngine
from my_agent.runtime.loop import AgentLoop, RunOptions
from my_agent.runtime.reducer import reduce_run
from my_agent.storage.in_memory_event_store import InMemoryEventStore
from my_agent.tools.builtin.echo import EchoTool
from my_agent.tools.builtin.planning import PLAN_EXECUTION_GUIDANCE, PLAN_PROMPT, planning_policy
from my_agent.tools.executor import DefaultToolExecutor
from my_agent.tools.registry import ToolRegistry


def update(revision=0, *, status="in_progress", objective="Deliver report and table"):
    return {
        "expected_revision": revision,
        "objective": objective,
        "reason": "Observed progress",
        "steps": [
            {
                "id": "report",
                "title": "Write report",
                "done_when": "Report checked",
                "status": status,
            },
            {
                "id": "table",
                "title": "Write table",
                "done_when": "Table checked",
                "status": "pending",
            },
        ],
    }


def call(identifier="plan1", arguments=None):
    return ModelResponse(
        tool_calls=[
            ToolCall(
                call_id=identifier,
                name="update_plan",
                arguments=arguments or update(),
            )
        ]
    )


class Provider:
    name = "offline-scripted"

    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    async def generate(self, request):
        self.requests.append(request.model_copy(deep=True))
        return next(self.responses)


def build(path, responses, *, store=None, enabled=True, compactor=None, **options):
    provider = Provider(responses)
    store = store or InMemoryEventStore()
    registry = ToolRegistry([EchoTool()])
    runtime = AgentLoop(
        provider=provider,
        context_builder=DefaultContextBuilder(),
        registry=registry,
        executor=DefaultToolExecutor(registry),
        policy=DefaultPolicyEngine(),
        event_store=store,
        options=RunOptions(workspace=path, task_planning_enabled=enabled, max_turns=30, **options),
        context_compactor=compactor,
    )
    return AgentService(runtime, store), runtime, store, provider


def view(request):
    items = [item for item in request.items if item.runtime_source == "task_plan"]
    assert len(items) == 1
    assert items[0].role == "user"  # Wire carrier only; trusted runtime provenance is separate.
    assert items[0].context_trust == "structure_validated_untrusted"
    head, payload = items[0].content.rsplit("\n", 1)
    result = json.loads(payload)
    assert head + "\n" == (PLAN_VIEW_HEADER if result["exists"] else PLAN_STATE_HEADER)
    assert items[0].content.count(PLAN_EXECUTION_GUIDANCE) == int(result["exists"])
    return result


@pytest.fixture(autouse=True)
def no_model_network(monkeypatch):
    import socket

    import httpx

    def forbidden(*args, **kwargs):
        raise AssertionError("Offline verification must not access the network")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.mark.asyncio
async def test_updates_auto_injection_no_query_and_final_diagnostics(tmp_path):
    revised = update(1, status="completed")
    service, runtime, store, provider = build(
        tmp_path,
        [
            call(),
            ModelResponse(
                tool_calls=[ToolCall(call_id="e1", name="echo", arguments={"text": "work"})]
            ),
            call("plan2", revised),
            ModelResponse(final_text="Report delivered; table missing."),
        ],
    )
    result = await service.start("Produce both files", model="test", instructions="Original")
    assert result.state.status == RunStatus.COMPLETED
    assert [view(r)["revision"] for r in provider.requests] == [0, 1, 1, 2]
    assert view(provider.requests[-1])["plan"]["steps"][0]["status"] == "completed"
    assert view(provider.requests[-1])["plan"]["steps"][1]["status"] == "pending"
    for request in provider.requests:
        names = [spec.name for spec in request.tools]
        assert names.count("update_plan") == 1
        assert "get_plan" not in names and "read_current_plan" not in names
        assert PLAN_PROMPT in request.instructions
    assert (await runtime.read_current_plan(result.state.run_id))["revision"] == 2
    events = await store.load(result.state.run_id)
    assert reduce_run(events).plan == result.state.plan
    assert events[-1].payload["plan_at_final"]["plan"]["steps"][1]["status"] == "pending"
    # Full immutable output remains in the event, even though context replaces old snapshots.
    output = next(e.payload["output"] for e in events if e.type == EventType.TOOL_COMPLETED)
    assert json.loads(output)["plan"]["steps"][0]["status"] == "in_progress"
    assert result.state.output == "Report delivered; table missing."
    assert not any(item.runtime_source == "task_plan" for item in result.state.items)


@pytest.mark.asyncio
async def test_conflict_noop_and_failed_transition_preserve_state(tmp_path):
    omitted = update(1)
    omitted["steps"] = omitted["steps"][:1]
    service, _, _, provider = build(
        tmp_path,
        [
            call(),
            call("stale", update(0)),
            call("noop", update(1)),
            call("drop", omitted),
            ModelResponse(final_text="Stopped"),
        ],
    )
    result = await service.start("work", model="test", instructions="")
    assert result.state.plan.revision == 1
    assert sum(e.type == EventType.PLAN_UPDATED for e in result.events) == 1
    failed = [
        json.loads(e.payload["output"]) for e in result.events if e.type == EventType.TOOL_FAILED
    ]
    assert [e["error_code"] for e in failed] == ["revision_conflict", "invalid_transition"]
    assert all(e["revision"] == 1 and len(e["plan"]["steps"]) == 2 for e in failed)
    assert all(view(request)["revision"] == 1 for request in provider.requests[1:])
    # Projection removes stale plan bodies, but must retain actionable tool errors.
    assert any(
        "revision_conflict" in (item.content or "")
        for item in provider.requests[2].items
        if item.kind == "tool_result"
    )
    assert any(
        "invalid_transition" in (item.content or "")
        for item in provider.requests[-1].items
        if item.kind == "tool_result"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"expected_revision": -1},
        {"expected_revision": "0"},
        {"objective": " "},
        {"reason": " "},
        {"steps": []},
        {"run_id": "other"},
        {"steps": [update()["steps"][0]] * 2},
        {"steps": [dict(step, status="in_progress") for step in update()["steps"]]},
        {"steps": [dict(update()["steps"][0], status="blocked")]},
        {"steps": [dict(update()["steps"][0], status="cancelled")]},
        {"steps": [dict(update()["steps"][0], status="passed")]},
        {"steps": [dict(update()["steps"][0], id=str(n)) for n in range(21)]},
    ],
)
def test_invalid_plan_arguments(change):
    with pytest.raises(ValidationError):
        PlanUpdate.model_validate({**update(), **change})


@pytest.mark.asyncio
async def test_large_plan_rejected_without_truncating_existing_work(tmp_path):
    big = update(1)
    big["steps"] = [
        dict(update()["steps"][0], id=ident, status="pending", done_when="Full requirement " * 50)
        for ident in ["report", "table", "extra1", "extra2", "extra3", "extra4", "extra5", "extra6"]
    ]
    service, _, _, _ = build(
        tmp_path, [call(), call("big", big), ModelResponse(final_text="Blocked")]
    )
    result = await service.start("work", model="test", instructions="")
    assert result.state.plan.revision == 1
    assert len(result.state.plan.steps) == 2
    assert any(e.payload.get("error_code") == "plan_too_large" for e in result.events)


@pytest.mark.asyncio
async def test_two_writes_in_one_model_response_both_rejected(tmp_path):
    response = ModelResponse(
        tool_calls=[
            ToolCall(call_id=f"p{n}", name="update_plan", arguments=update()) for n in range(2)
        ]
    )
    service, _, _, provider = build(tmp_path, [response, ModelResponse(final_text="Done")])
    result = await service.start("work", model="test", instructions="")
    assert result.state.plan is None
    assert sum(e.payload.get("error_code") == "multiple_plan_updates" for e in result.events) == 2
    assert view(provider.requests[-1])["revision"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["proposed", "authorized", "started", "committed", "result"])
async def test_interruption_recovery_no_duplicate_commit_or_deadline_reset(tmp_path, boundary):
    service, _, _, _ = build(tmp_path, [call(), ModelResponse(final_text="done")])
    original = await service.start("work", model="test", instructions="")
    kind = {
        "proposed": EventType.TOOL_PROPOSED,
        "authorized": EventType.TOOL_AUTHORIZED,
        "started": EventType.TOOL_STARTED,
        "committed": EventType.PLAN_UPDATED,
        "result": EventType.TOOL_COMPLETED,
    }[boundary]
    endpoint = next(e.sequence for e in original.events if e.type == kind)
    restored = InMemoryEventStore()
    for event in original.events[:endpoint]:
        restored._events[event.run_id].append(event.model_copy(deep=True))
    service, _, _, provider = build(
        tmp_path, [ModelResponse(final_text="Recovered")], store=restored, enabled=False
    )
    result = await service.recover(original.state.run_id)
    assert result.state.status == RunStatus.COMPLETED
    assert sum(e.type == EventType.PLAN_UPDATED for e in result.events) == 1
    assert view(provider.requests[0])["revision"] == 1
    assert result.state.budget.deadline_at == original.state.budget.deadline_at
    assert result.state.plan == original.state.plan


@pytest.mark.asyncio
async def test_old_run_remains_disabled_even_if_process_option_now_enabled(tmp_path):
    service, _, _, _ = build(tmp_path, [ModelResponse(final_text="done")], enabled=False)
    original = await service.start("work", model="test", instructions="original")
    restored = InMemoryEventStore()
    restored._events[original.state.run_id] = [original.events[0]]
    service, _, _, provider = build(tmp_path, [ModelResponse(final_text="done")], store=restored)
    result = await service.recover(original.state.run_id)
    assert result.state.task_planning_policy is None
    assert provider.requests[0].instructions == "original"
    assert "update_plan" not in [spec.name for spec in provider.requests[0].tools]
    assert not any(item.runtime_source == "task_plan" for item in provider.requests[0].items)


@pytest.mark.asyncio
async def test_follow_up_has_new_empty_plan_not_old_completed_or_pending_steps(tmp_path):
    service, runtime, _, provider = build(
        tmp_path,
        [call(), ModelResponse(final_text="partial"), ModelResponse(final_text="new task")],
    )
    original = await service.start("work", model="test", instructions="")
    second = await service.follow_up(
        original.state.conversation_id, "new question", model="test", instructions=""
    )
    assert second.state.plan is None
    assert view(provider.requests[-1]) == {"exists": False, "revision": 0}
    assert (await runtime.read_current_plan(original.state.run_id))["revision"] == 1


class LosingCompactor:
    def __init__(self):
        self.inputs = []

    async def compact(self, items):
        self.inputs.append(items)
        # Deliberately forget the plan and even make a contradictory completion claim.
        return ContextCompactionResult(
            replacement=ModelInputItem.message("user", "Old summary says all work completed"),
            summary={"goal": "old summary"},
            prompt_version="offline-v1",
            compactor="scripted",
        )


@pytest.mark.asyncio
async def test_real_context_compaction_does_not_lose_plan(tmp_path):
    compactor = LosingCompactor()
    service, _, _, provider = build(
        tmp_path,
        [
            call(),
            ModelResponse(
                tool_calls=[ToolCall(call_id="echo", name="echo", arguments={"text": "X" * 16000})]
            ),
            ModelResponse(final_text="partial"),
        ],
        compactor=compactor,
        context_management_v2=False,
        compaction_threshold_tokens=1000,
        compaction_keep_recent_items=0,
    )
    result = await service.start("work", model="test", instructions="")
    assert any(e.type == EventType.CONTEXT_COMPACTED for e in result.events)
    assert compactor.inputs
    assert result.state.plan.revision == 1
    assert view(provider.requests[-1])["plan"]["steps"][1]["status"] == "pending"
    assert all(item.runtime_source != "task_plan" for batch in compactor.inputs for item in batch)


def test_view_is_data_complete_and_budgeted_in_request():
    state = RunState(run_id=uuid4(), task_planning_policy=planning_policy(), instructions="safe")
    off = DefaultContextBuilder().build(state.model_copy(update={"task_planning_policy": None}), [])
    on = DefaultContextBuilder().build(state, [])
    estimator = HeuristicTokenEstimator()
    assert estimator.estimate_request(on) > estimator.estimate_request(off)
    assert view(on) == current_plan_view(state)
    assert on.instructions == off.instructions


@pytest.mark.asyncio
async def test_terminal_and_expired_run_cannot_change_plan(tmp_path):
    service, runtime, store, _ = build(tmp_path, [call(), ModelResponse(final_text="partial")])
    original = await service.start("work", model="test", instructions="")
    lock = __import__("asyncio").Lock()
    attempt = ToolCall(call_id="late", name="update_plan", arguments=update(1))
    outcome = await runtime._plans.update(original.state.run_id, attempt, lock)
    assert outcome.error_code == "plan_not_active"
    assert len(await store.load(original.state.run_id)) == len(original.events)
    # Keep only run.started and materialize an already expired original deadline.
    expired = original.events[0].model_copy(deep=True)
    expired.payload["budget"]["deadline_at"] = (
        datetime.now(UTC) - timedelta(seconds=1)
    ).isoformat()
    store._events[original.state.run_id] = [expired]
    outcome = await runtime._plans.update(original.state.run_id, attempt, lock)
    assert outcome.error_code == "deadline_exhausted"
    assert len(await store.load(original.state.run_id)) == 1


@pytest.mark.asyncio
async def test_v2_repeated_compression_keeps_latest_complete_plan(tmp_path):
    compactor = LosingCompactor()
    responses = [call()]
    responses.extend(
        ModelResponse(
            tool_calls=[
                ToolCall(
                    call_id=f"echo{n}",
                    name="echo",
                    arguments={"text": str(n) + "X" * 2300},
                )
            ]
        )
        for n in range(14)
    )
    responses.extend(
        [
            call("finish-report", update(1, status="completed")),
            ModelResponse(final_text="Report ready; table incomplete"),
        ]
    )
    service, _, _, provider = build(
        tmp_path,
        responses,
        compactor=compactor,
        context_management_v2=True,
        model_context_window_tokens=10000,
        max_output_tokens_per_call=512,
    )
    result = await service.start("Produce report and table", model="test", instructions="")
    assert result.state.status == RunStatus.COMPLETED
    assert sum(e.type == EventType.CONTEXT_COMPACTED for e in result.events) >= 2
    assert all(view(r)["revision"] == 1 for r in provider.requests[1:-1])
    latest = view(provider.requests[-1])
    assert latest["revision"] == 2
    assert latest["plan"]["steps"][0]["status"] == "completed"
    assert latest["plan"]["steps"][1]["done_when"] == "Table checked"
    assert latest["plan"]["steps"][1]["status"] == "pending"
    assert all(item.runtime_source != "task_plan" for batch in compactor.inputs for item in batch)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "boundary", [EventType.TOOL_STARTED, EventType.PLAN_UPDATED, EventType.TOOL_COMPLETED]
)
async def test_sqlite_reopen_after_actual_stream_interruption(tmp_path, boundary):
    from my_agent.storage.sqlalchemy_store import SqlAlchemyEventStore

    url = f"sqlite+aiosqlite:///{(tmp_path / 'interrupted.db').as_posix()}"
    first_store = SqlAlchemyEventStore(url)
    await first_store.initialize()
    _, runtime, _, _ = build(tmp_path, [call()], store=first_store)
    stream = runtime.start("Produce both deliverables", model="test", instructions="safe")
    run_id = None
    try:
        async for event in stream:
            run_id = event.run_id
            if event.type == boundary:
                break
    finally:
        await stream.aclose()
    original = reduce_run(await first_store.load(run_id))
    assert original.status == RunStatus.RUNNING
    await first_store.close()
    second_store = SqlAlchemyEventStore(url)
    await second_store.initialize()
    try:
        service, _, _, provider = build(
            tmp_path,
            [ModelResponse(final_text="Partial delivery")],
            store=second_store,
            enabled=False,
        )
        result = await service.recover(run_id)
        assert result.state.status == RunStatus.COMPLETED
        assert result.state.budget.deadline_at == original.budget.deadline_at
        assert sum(e.type == EventType.PLAN_UPDATED for e in result.events) == 1
        assert view(provider.requests[0])["revision"] == 1
        # Preserve complete synthetic trace alongside this test's database.
        (tmp_path / "events.json").write_text(
            json.dumps(
                [e.model_dump(mode="json") for e in result.events], ensure_ascii=False, indent=2
            ),
            encoding="utf-8",
        )
        (tmp_path / "requests.json").write_text(
            json.dumps(
                [r.model_dump(mode="json") for r in provider.requests], ensure_ascii=False, indent=2
            ),
            encoding="utf-8",
        )
    finally:
        await second_store.close()


@pytest.mark.asyncio
async def test_tiny_window_fails_before_provider_without_omitting_plan(tmp_path):
    service, _, _, provider = build(
        tmp_path,
        [],
        model_context_window_tokens=4096,
        max_output_tokens_per_call=512,
    )
    result = await service.start("work", model="test", instructions="X" * 12000)
    assert provider.requests == []
    assert result.events[-1].type == EventType.RUN_BUDGET_EXHAUSTED
    assert result.events[-1].payload["dimension"] == "context_window"


@pytest.mark.asyncio
async def test_cancel_at_safe_boundary_leaves_no_new_execution(tmp_path):
    service, _, _, _ = build(tmp_path, [call(), ModelResponse(final_text="partial")])
    original = await service.start("work", model="test", instructions="")
    endpoint = next(e.sequence for e in original.events if e.type == EventType.TOOL_COMPLETED)
    restored = InMemoryEventStore()
    restored._events[original.state.run_id] = original.events[:endpoint]
    service, runtime, _, provider = build(tmp_path, [], store=restored)
    result = await service.cancel(original.state.run_id)
    assert result.state.status == RunStatus.CANCELLED
    assert result.state.plan.revision == 1
    with pytest.raises(ValueError, match="not recoverable"):
        await service.recover(original.state.run_id)
    assert provider.requests == []
    assert (await runtime.read_current_plan(original.state.run_id))["revision"] == 1


@pytest.mark.asyncio
async def test_corrupted_plan_events_rejected_on_replay(tmp_path):
    service, _, _, _ = build(tmp_path, [call(), ModelResponse(final_text="partial")])
    original = await service.start("work", model="test", instructions="")
    for field, value in [
        ("arguments_sha256", "0" * 64),
        ("plan", {**original.state.plan.model_dump(mode="json"), "revision": 8}),
    ]:
        events = [e.model_copy(deep=True) for e in original.events]
        committed = next(e for e in events if e.type == EventType.PLAN_UPDATED)
        committed.payload[field] = value
        with pytest.raises(ValueError):
            reduce_run(events)


@pytest.mark.asyncio
async def test_concurrent_same_call_commits_once_with_sequence_conflict(tmp_path):
    import asyncio

    class CompetingStore(InMemoryEventStore):
        async def append(self, run_id, event_type, payload, **kwargs):
            if event_type == EventType.PLAN_UPDATED:
                await asyncio.sleep(0)  # Both writers can observe the same event prefix.
            return await super().append(run_id, event_type, payload, **kwargs)

    service, _, _, _ = build(tmp_path, [call(), ModelResponse(final_text="partial")])
    original = await service.start("work", model="test", instructions="")
    endpoint = next(e.sequence for e in original.events if e.type == EventType.TOOL_STARTED)
    store = CompetingStore()
    store._events[original.state.run_id] = original.events[:endpoint]
    _, runtime, _, _ = build(tmp_path, [], store=store)
    source_call = ToolCall.model_validate(original.events[endpoint - 1].payload["call"])
    results = await asyncio.gather(
        *[
            runtime._plans.update(original.state.run_id, source_call, asyncio.Lock())
            for _ in range(2)
        ]
    )
    assert all(result.error_code is None for result in results)
    assert sum(result.event is not None for result in results) == 1
    assert reduce_run(await store.load(original.state.run_id)).plan.revision == 1
    bad = source_call.model_copy(update={"arguments": update(1)})
    refused = await runtime._plans.update(original.state.run_id, bad, asyncio.Lock())
    assert refused.error_code == "idempotency_conflict"


@pytest.mark.asyncio
async def test_changed_contract_stops_recovery_before_model(tmp_path):
    service, _, _, _ = build(tmp_path, [ModelResponse(final_text="done")])
    original = await service.start("work", model="test", instructions="")
    started = original.events[0].model_copy(deep=True)
    started.payload["task_planning_policy"]["prompt_sha256"] = "0" * 64
    store = InMemoryEventStore()
    store._events[original.state.run_id] = [started]
    service, _, _, provider = build(tmp_path, [], store=store)
    with pytest.raises(ValueError, match="planning contract differs"):
        await service.recover(original.state.run_id)
    assert provider.requests == []


@pytest.mark.asyncio
async def test_composition_flag_and_instruction_snapshot_offline(tmp_path, monkeypatch):
    import hashlib

    from my_agent.composition.bootstrap import build_container
    from my_agent.composition.settings import Settings

    monkeypatch.delenv("MY_AGENT_TASK_PLANNING_ENABLED", raising=False)
    assert Settings().task_planning_enabled is False
    monkeypatch.setenv("MY_AGENT_TASK_PLANNING_ENABLED", "true")
    assert Settings().task_planning_enabled is True
    monkeypatch.setattr("my_agent.composition.bootstrap.system_home", lambda: tmp_path / "home")
    settings = Settings(
        provider="demo",
        workspace=tmp_path / "workspace",
        compaction_enabled=False,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'composition.db').as_posix()}",
        api_capture_directory=tmp_path / "captures",
        task_planning_enabled=True,
    )
    container = await build_container(settings)
    try:
        names = [spec.name for spec in container.runtime.tool_specs]
        assert names.count("update_plan") == 1
        assert "get_plan" not in names and "read_current_plan" not in names
        text, snapshot = await container.runtime._run_instructions(settings.workspace, "User goal")
        assert PLAN_PROMPT in text
        assert snapshot["sha256"] == hashlib.sha256(text.encode()).hexdigest()
        assert snapshot["sources"][-1]["version"] == "task-planning-v1"
    finally:
        await container.close()


def test_plan_state_wire_encoding_not_system_or_assistant_prefill():
    from my_agent.models.providers.anthropic import AnthropicMessagesProvider
    from my_agent.models.providers.openai import OpenAIResponsesProvider

    state = RunState(
        run_id=uuid4(),
        task_planning_policy=planning_policy(),
        instructions="Trusted instructions",
        items=[ModelInputItem.message("user", "Actual user request")],
    )
    request = DefaultContextBuilder().build(state, [])
    wire = [OpenAIResponsesProvider._to_openai_item(item) for item in request.items]
    assert wire[-1]["role"] == "user"
    system, messages = AnthropicMessagesProvider._to_anthropic_messages(
        request.instructions, request.items
    )
    assert system == "Trusted instructions"
    assert messages[-1]["role"] == "user"
    assert "NOT a new user request" in messages[-1]["content"]


@pytest.mark.asyncio
async def test_absent_plan_guidance_omitted_across_failed_update_and_first_commit(tmp_path):
    bad = update()
    del bad["expected_revision"]
    service, _, _, provider = build(
        tmp_path,
        [
            call("bad", bad),
            call("valid"),
            ModelResponse(final_text="done"),
        ],
    )
    result = await service.start("work", model="test", instructions="original")
    assert result.state.plan.revision == 1
    assert [view(r)["revision"] for r in provider.requests] == [0, 0, 1]
    assert PLAN_EXECUTION_GUIDANCE not in provider.requests[0].instructions
    assert all(
        PLAN_EXECUTION_GUIDANCE not in (i.content or "")
        for r in provider.requests[:2]
        for i in r.items
    )
    assert any(
        "invalid_arguments" in (i.content or "")
        for i in provider.requests[1].items
        if i.kind == "tool_result"
    )
    projected = project_plan(provider.requests[-1], result.state)
    twice = project_plan(projected, result.state)
    assert projected.items == twice.items
    assert view(twice)["revision"] == 1


@pytest.mark.asyncio
async def test_simple_run_and_recovery_before_first_plan_no_guidance(tmp_path):
    service, _, _, provider = build(tmp_path, [ModelResponse(final_text="hi")])
    original = await service.start("simple greeting", model="test", instructions="original")
    assert original.state.plan is None
    assert view(provider.requests[0]) == {"exists": False, "revision": 0}
    restored = InMemoryEventStore()
    restored._events[original.state.run_id] = [original.events[0]]
    service, _, _, recovery_provider = build(
        tmp_path, [ModelResponse(final_text="hello")], store=restored
    )
    recovered = await service.recover(original.state.run_id)
    assert view(recovery_provider.requests[0]) == {"exists": False, "revision": 0}
    assert recovered.state.budget.deadline_at == original.state.budget.deadline_at
