"""Run a minimal real-Provider continuous-conversation acceptance check."""

from __future__ import annotations

import asyncio
import json
import tempfile
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from fastapi.testclient import TestClient

from my_agent.apps.api import create_app
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import AgentEvent, EventType, SensitivityLevel
from my_agent.domain.models import (
    ModelCapabilities,
    ModelPricing,
    ModelRoute,
    RunBudget,
    RunStatus,
)
from my_agent.models.providers.deepseek import DEEPSEEK_DEFAULT_MODEL

_CODE = "ORCHID-741"
_INSTRUCTIONS = (
    "This is a deterministic conversation-continuity check. When asked to remember a code, "
    "reply exactly ACK. When asked to recall it, reply with only the code and no punctuation."
)
_STEERING_RESULT = "STEERING-APPLIED"
_STEERING_INSTRUCTIONS = (
    "Follow the most recent user message. For the initial request reply exactly DRAFT. "
    f"If the user corrects the request, reply exactly {_STEERING_RESULT}."
)
_WEBSOCKET_RESULT = "WEBSOCKET-OK"


def verify_real_websocket(root: Path) -> tuple[bool, dict[str, Any]]:
    settings = Settings(
        provider="deepseek",
        database_url=f"sqlite+aiosqlite:///{(root / 'websocket.db').as_posix()}",
        workspace=root,
        instructions=f"Reply exactly {_WEBSOCKET_RESULT} and nothing else.",
        model_routes=[
            ModelRoute(
                route_id="deepseek-primary",
                catalog_version="phase1-catalog-v1",
                provider="deepseek",
                model=DEEPSEEK_DEFAULT_MODEL,
                capabilities=ModelCapabilities(streaming=True, tool_calling=True),
                pricing=ModelPricing(
                    version="phase1-verification-v1",
                    input_usd_per_million_tokens=Decimal(1),
                    output_usd_per_million_tokens=Decimal(1),
                ),
                max_task_difficulty="complex",
            )
        ],
    )
    application = create_app(settings)
    frames: list[dict[str, Any]] = []
    with TestClient(application) as client:
        capability_view = client.get("/v1/capabilities").json()
        with client.websocket_connect("/v1/ws") as ws:
            ws.send_json(
                {
                    "request_id": "real-websocket",
                    "action": "start",
                    "input": "Return the required verification response.",
                    "budget": {
                        "max_turns": 2,
                        "max_total_tokens": 10000,
                        "max_output_tokens_per_call": 128,
                        "max_wall_time_seconds": 60,
                        "max_cost_usd": "0.1",
                        "pricing": {
                            "version": "phase1-verification-v1",
                            "input_usd_per_million_tokens": "1",
                            "output_usd_per_million_tokens": "1",
                        },
                    },
                }
            )
            while True:
                frame: dict[str, Any] = ws.receive_json()
                frames.append(frame)
                if frame["type"] in {"operation.completed", "error"}:
                    break
    events = [frame["event"] for frame in frames if frame["type"] == "event"]
    completed = next((event for event in events if event["type"] == "run.completed"), None)
    model_started = next((event for event in events if event["type"] == "model.started"), None)
    model_completed = next((event for event in events if event["type"] == "model.completed"), None)
    route_selected = next(
        (event for event in events if event["type"] == "model.route_selected"), None
    )
    model_failed = next((event for event in events if event["type"] == "model.failed"), None)
    failure_text = str(model_failed["payload"].get("error", "")) if model_failed else ""
    checks = {
        "event_types": [event["type"] for event in events],
        "model_failure_category": (
            model_failed["payload"].get("category") if model_failed is not None else None
        ),
        "model_failure_types": (
            str(model_failed["payload"].get("error", "")).split(":", maxsplit=2)[:2]
            if model_failed is not None
            else []
        ),
        "model_failure_signals": {
            signal: signal.lower() in failure_text.lower()
            for signal in (
                "different loop",
                "event loop is closed",
                "aclose",
                "generator",
                "cancel scope",
                "timeout",
            )
        },
        "has_events": bool(events),
        "transport_completed": frames[-1]["type"] == "operation.completed",
        "has_delta": any(event["type"] == "message.delta" for event in events),
        "run_completed": completed is not None,
        "output_cap_forwarded": model_started is not None
        and model_started["payload"].get("max_output_tokens") == 128,
        "usage_within_total": model_completed is not None
        and int(model_completed["payload"]["usage"].get("total_tokens", 0)) <= 10000,
        "budget_snapshotted": all(
            events[0]["payload"].get("budget", {}).get(key) == value
            for key, value in {
                "max_turns": 2,
                "max_total_tokens": 10000,
                "max_output_tokens_per_call": 128,
                "max_wall_time_seconds": 60.0,
                "max_cost_usd": "0.1",
            }.items()
        )
        and bool(events[0]["payload"].get("budget", {}).get("deadline_at")),
        "versioned_cost_recorded": model_completed is not None
        and Decimal(model_completed["payload"].get("estimated_cost_usd", "0")) > 0
        and events[0]["payload"]["budget"]["pricing"]["version"] == "phase1-verification-v1",
        "route_selected": route_selected is not None
        and model_started is not None
        and route_selected["payload"].get("route_id") == "deepseek-primary"
        and route_selected["payload"].get("catalog_version") == "phase1-catalog-v1"
        and route_selected.get("model_call_id") == model_started.get("model_call_id"),
        "expected_output": completed is not None
        and str(completed["payload"].get("output", "")).strip() == _WEBSOCKET_RESULT,
        "capability_view": capability_view["provider"] == "router"
        and capability_view["default_model"] == "auto"
        and capability_view["capabilities"]
        == {
            "streaming": True,
            "tool_calling": True,
            "reasoning_effort": False,
            "prompt_caching": False,
        }
        and events[0]["payload"].get("model_capabilities") == capability_view["capabilities"],
    }
    acceptance_keys = {
        "has_events",
        "transport_completed",
        "has_delta",
        "run_completed",
        "output_cap_forwarded",
        "usage_within_total",
        "budget_snapshotted",
        "versioned_cost_recorded",
        "route_selected",
        "expected_output",
        "capability_view",
    }
    return all(bool(checks[key]) for key in acceptance_keys), checks


async def verify_real_segmented_context(root: Path) -> tuple[bool, dict[str, Any]]:
    settings = Settings(
        provider="deepseek",
        database_url=f"sqlite+aiosqlite:///{(root / 'segmented-context.db').as_posix()}",
        workspace=root,
        instructions=_INSTRUCTIONS,
        conversation_history_max_messages=2,
        conversation_summary_segment_messages=2,
        conversation_summary_max_segments=2,
    )
    container = await build_container(settings)
    conversation_id = uuid4()
    first_run_id = conversation_id
    second_run_id = uuid4()
    try:
        await container.event_store.append(
            first_run_id,
            EventType.RUN_STARTED,
            {
                "input": f"Remember the verification code {_CODE}.",
                "model": settings.resolved_model,
                "instructions": settings.instructions,
            },
            expected_sequence=0,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            first_run_id,
            EventType.MESSAGE_COMPLETED,
            {"role": "assistant", "content": "ACK"},
            expected_sequence=1,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            first_run_id,
            EventType.RUN_COMPLETED,
            {"output": "ACK"},
            expected_sequence=2,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            second_run_id,
            EventType.RUN_STARTED,
            {
                "input": "This is unrelated filler for the recent context window.",
                "model": settings.resolved_model,
                "instructions": settings.instructions,
            },
            expected_sequence=0,
            conversation_id=conversation_id,
            parent_run_id=first_run_id,
        )
        await container.event_store.append(
            second_run_id,
            EventType.MESSAGE_COMPLETED,
            {"role": "assistant", "content": "FILLER"},
            expected_sequence=1,
            conversation_id=conversation_id,
        )
        await container.event_store.append(
            second_run_id,
            EventType.RUN_COMPLETED,
            {"output": "FILLER"},
            expected_sequence=2,
            conversation_id=conversation_id,
        )
        result = await container.service.follow_up(
            conversation_id,
            "What verification code did I ask you to remember?",
            model=settings.resolved_model,
            instructions=settings.instructions,
        )
        compacted = next(
            (
                event
                for event in result.events
                if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED
            ),
            None,
        )
        window = next(
            (event for event in result.events if event.type == EventType.CONTEXT_WINDOW_SELECTED),
            None,
        )
        source = compacted.payload.get("source") if compacted is not None else None
        source_payload = cast(dict[str, Any], source) if isinstance(source, dict) else None
        checks = {
            "event_types": [event.type.value for event in result.events],
            "run_completed": result.state.status == RunStatus.COMPLETED,
            "exact_recall": result.state.output is not None
            and result.state.output.strip() == _CODE,
            "compaction_recorded": compacted is not None,
            "untrusted": compacted is not None
            and compacted.payload.get("trust_level") == "structure_validated_untrusted",
            "non_nested": compacted is not None and compacted.payload.get("nesting_depth") == 1,
            "raw_source_only": source_payload is not None
            and source_payload.get("contains_summary") is False,
            "window_recorded": window is not None,
            "one_summary_selected": window is not None
            and window.payload.get("summary_segments_selected") == 1,
            "two_raw_selected": window is not None
            and window.payload.get("raw_messages_selected") == 2,
        }
        return all(bool(value) for key, value in checks.items() if key != "event_types"), checks
    finally:
        await container.close()


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="my-agent-phase1-") as temporary:
        root = Path(temporary)
        database_url = f"sqlite+aiosqlite:///{(root / 'conversation.db').as_posix()}"
        settings = Settings(
            provider="deepseek",
            database_url=database_url,
            workspace=root,
            instructions=_INSTRUCTIONS,
        )
        (
            context_compaction_verified,
            context_compaction_checks,
        ) = await verify_real_segmented_context(root)
        first_container = await build_container(settings)
        try:
            first = await first_container.service.start(
                f"Remember the verification code {_CODE}.",
                model=settings.resolved_model,
                instructions=settings.instructions,
            )
            conversation_id = first.state.conversation_id
            if conversation_id is None:
                raise RuntimeError("New run did not expose a conversation_id.")
        finally:
            await first_container.close()

        second_container = await build_container(settings)
        try:
            second = await second_container.service.follow_up(
                conversation_id,
                "What verification code did I ask you to remember?",
                model=settings.resolved_model,
                instructions=settings.instructions,
            )
            second_before_retry = await second_container.event_store.load(second.state.run_id)
            retried = await second_container.service.retry(second.state.run_id)
            undo_view = await second_container.service.undo(conversation_id)
            second_after_undo = await second_container.event_store.load(second.state.run_id)
            conversation = undo_view
            steering_events: list[AgentEvent] = []
            steering_stream = second_container.runtime.start(
                "Give the initial response now.",
                model=settings.resolved_model,
                instructions=_STEERING_INSTRUCTIONS,
            )
            while True:
                event = await anext(steering_stream)
                steering_events.append(event)
                if event.type == EventType.MESSAGE_DELTA:
                    break
            steering_request = await second_container.runtime.steer(
                steering_events[0].run_id,
                f"Correction: reply exactly {_STEERING_RESULT}.",
            )
            steering_events.extend([event async for event in steering_stream])
            steering = await second_container.service.get(steering_events[0].run_id)
            reasoning_guard = await second_container.service.start(
                "This content must not reach the Provider.",
                model=settings.resolved_model,
                instructions=settings.instructions,
                budget=RunBudget(
                    reasoning_effort="high",
                    max_output_tokens_per_call=32,
                    max_cost_usd=Decimal("0.1"),
                    pricing=ModelPricing(
                        version="phase1-verification-v1",
                        input_usd_per_million_tokens=Decimal(1),
                        output_usd_per_million_tokens=Decimal(1),
                    ),
                ),
            )
        finally:
            await second_container.close()

        websocket_verified, websocket_checks = verify_real_websocket(root)

        causal_chain = (
            first.events[0].parent_event_id is None
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(first.events)
            )
            and second.events[0].parent_event_id == first.events[-1].id
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(second.events)
            )
            and retried.events[0].parent_event_id == second.events[-1].id
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(retried.events)
            )
        )
        content_types = {
            EventType.RUN_STARTED,
            EventType.MODEL_COMPLETED,
            EventType.MESSAGE_COMPLETED,
            EventType.RUN_COMPLETED,
        }
        content_is_sensitive = all(
            event.sensitivity == SensitivityLevel.SENSITIVE
            for event in [*first.events, *second.events]
            if event.type in content_types
        )
        model_started_ids = [
            event.model_call_id
            for event in [*first.events, *second.events]
            if event.type == EventType.MODEL_STARTED
        ]
        model_result_ids = [
            event.model_call_id
            for event in [*first.events, *second.events]
            if event.type in {EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}
        ]
        model_calls_correlated = (
            bool(model_started_ids)
            and all(model_call_id is not None for model_call_id in model_started_ids)
            and model_started_ids == model_result_ids
        )
        streamed_text = all(
            any(event.type == EventType.MESSAGE_DELTA for event in run.events)
            and "".join(
                str(event.payload["delta"])
                for event in run.events
                if event.type == EventType.MESSAGE_DELTA
            )
            == (run.state.output or "")
            for run in (first, second)
        )
        steering_applied_event = next(
            (event for event in steering.events if event.type == EventType.STEERING_APPLIED),
            None,
        )
        steering_model_starts = [
            event for event in steering.events if event.type == EventType.MODEL_STARTED
        ]
        steering_model_results = [
            event
            for event in steering.events
            if event.type in {EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}
        ]
        steering_safe_point = (
            steering_applied_event is not None
            and len(steering_model_starts) == 2
            and [event.model_call_id for event in steering_model_starts]
            == [event.model_call_id for event in steering_model_results]
            and any(
                event.type == EventType.MESSAGE_COMPLETED
                and event.sequence < steering_applied_event.sequence
                for event in steering.events
            )
            and steering_applied_event.sequence < steering_model_starts[1].sequence
        )
        steering_applied = (
            steering.state.status == RunStatus.COMPLETED
            and steering.state.output is not None
            and steering.state.output.strip() == _STEERING_RESULT
            and sum(event.type == EventType.STEERING_REQUESTED for event in steering.events) == 1
            and any(
                event.type == EventType.STEERING_APPLIED
                and event.payload.get("request_event_ids") == [str(steering_request.id)]
                and event.sensitivity == SensitivityLevel.INTERNAL
                for event in steering.events
            )
            and steering_request.sensitivity == SensitivityLevel.SENSITIVE
            and steering_safe_point
            and "".join(
                str(event.payload["delta"])
                for event in steering.events
                if event.type == EventType.MESSAGE_DELTA
            ).endswith(_STEERING_RESULT)
        )
        retry_model_call_ids = [
            event.model_call_id for event in retried.events if event.type == EventType.MODEL_STARTED
        ]
        source_model_call_ids = [
            event.model_call_id for event in second.events if event.type == EventType.MODEL_STARTED
        ]
        retry_verified = (
            retried.state.status == RunStatus.COMPLETED
            and retried.state.output is not None
            and retried.state.output.strip() == _CODE
            and retried.state.retry_of_run_id == second.state.run_id
            and retried.state.parent_run_id == second.state.run_id
            and any(
                event.type == EventType.RUN_RETRY_STARTED
                and event.payload.get("source_run_id") == str(second.state.run_id)
                for event in retried.events
            )
            and bool(retry_model_call_ids)
            and set(retry_model_call_ids).isdisjoint(source_model_call_ids)
        )
        undo_verified = (
            conversation.conversation.undone_run_ids == [retried.state.run_id]
            and len(conversation.conversation.runs) == 4
            and second_before_retry == second_after_undo
            and all(
                message.run_id != retried.state.run_id
                for message in conversation.conversation.messages
            )
            and any(
                event.type == EventType.CONVERSATION_UNDO_APPLIED
                and event.payload.get("target_run_id") == str(retried.state.run_id)
                for event in conversation.events
            )
        )
        capabilities_snapshotted = all(
            run.state.model_capabilities is not None
            and run.state.model_capabilities.streaming
            and run.state.model_capabilities.tool_calling
            and not run.state.model_capabilities.reasoning_effort
            and not run.state.model_capabilities.prompt_caching
            for run in (first, second, retried, steering)
        )
        reasoning_guarded = (
            reasoning_guard.events[-1].type == EventType.RUN_BUDGET_EXHAUSTED
            and reasoning_guard.events[-1].payload.get("dimension") == "reasoning_capability"
            and all(event.type != EventType.MODEL_STARTED for event in reasoning_guard.events)
        )
        passed = (
            first.state.status == RunStatus.COMPLETED
            and second.state.status == RunStatus.COMPLETED
            and second.state.output is not None
            and second.state.output.strip() == _CODE
            and second.state.run_id != first.state.run_id
            and second.state.parent_run_id == first.state.run_id
            and len(conversation.conversation.runs) == 4
            and causal_chain
            and content_is_sensitive
            and model_calls_correlated
            and streamed_text
            and steering_applied
            and retry_verified
            and undo_verified
            and websocket_verified
            and capabilities_snapshotted
            and reasoning_guarded
            and context_compaction_verified
        )
        print(
            json.dumps(
                {
                    "provider": "deepseek",
                    "first_status": first.state.status.value,
                    "second_status": second.state.status.value,
                    "same_conversation": second.state.conversation_id == conversation_id,
                    "distinct_runs": second.state.run_id != first.state.run_id,
                    "parent_linked": second.state.parent_run_id == first.state.run_id,
                    "causal_chain_complete": causal_chain,
                    "content_is_sensitive": content_is_sensitive,
                    "model_calls_correlated": model_calls_correlated,
                    "streamed_text": streamed_text,
                    "steering_applied": steering_applied,
                    "steering_safe_point": steering_safe_point,
                    "retry_verified": retry_verified,
                    "undo_verified": undo_verified,
                    "websocket_verified": websocket_verified,
                    "websocket_checks": websocket_checks,
                    "capabilities_snapshotted": capabilities_snapshotted,
                    "reasoning_guarded_before_provider": reasoning_guarded,
                    "context_compaction_verified": context_compaction_verified,
                    "context_compaction_checks": context_compaction_checks,
                    "context_recall": second.state.output is not None
                    and second.state.output.strip() == _CODE,
                    "conversation_runs": len(conversation.conversation.runs),
                    "passed": passed,
                },
                ensure_ascii=False,
            )
        )
        return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
