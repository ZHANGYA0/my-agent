"""AgentEvent 流的结构不变量。

校验只依赖领域事件, 不读取数据库或调用外部系统。旧 schema 可以缺少新增信封字段;
一旦事件声明为 v3, 就必须满足完整因果链。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import pairwise
from math import isfinite
from typing import Any, cast
from uuid import UUID

from my_agent.domain.events import (
    CONTROL_RUN_OPERATIONS,
    AgentEvent,
    EventType,
    legacy_correlation_id,
)
from my_agent.domain.models import ApprovalScope, RiskLevel, SessionPermissionLevel


class EventStreamInvariantError(ValueError):
    """持久事实无法形成合法、可确定重放的事件流。"""


def _valid_artifact_lineage(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    typed_value = cast(dict[str, Any], value)
    artifact_id = typed_value.get("artifact_id")
    sha256 = typed_value.get("sha256")
    path = typed_value.get("path")
    return (
        isinstance(path, str)
        and bool(path)
        and "\\" not in path
        and not path.startswith("/")
        and ".." not in path.split("/")
        and isinstance(sha256, str)
        and len(sha256) == 64
        and all(character in "0123456789abcdef" for character in sha256)
        and artifact_id == f"sha256:{sha256}"
    )


def validate_run_events(events: Iterable[AgentEvent]) -> list[AgentEvent]:
    """校验单 Run 的顺序、生命周期和 v3 因果链接, 并返回有序副本。"""

    ordered = sorted(events, key=lambda event: event.sequence)
    if not ordered:
        return ordered
    run_id = ordered[0].run_id
    conversation_id = ordered[0].resolved_conversation_id
    if any(event.run_id != run_id for event in ordered):
        raise EventStreamInvariantError("Run event stream contains more than one run_id.")
    if any(event.resolved_conversation_id != conversation_id for event in ordered):
        raise EventStreamInvariantError("Run cannot change conversation_id.")
    expected_sequences = list(range(1, len(ordered) + 1))
    if [event.sequence for event in ordered] != expected_sequences:
        raise EventStreamInvariantError("Run event sequences must be contiguous from 1.")
    if ordered[0].type != EventType.RUN_STARTED:
        raise EventStreamInvariantError("Run must start with run.started.")
    if sum(event.type == EventType.RUN_STARTED for event in ordered) != 1:
        raise EventStreamInvariantError("Run must contain exactly one run.started event.")
    if any(event.parent_run_id is not None for event in ordered[1:]):
        raise EventStreamInvariantError("parent_run_id is only valid on the first run event.")
    if len({event.id for event in ordered}) != len(ordered):
        raise EventStreamInvariantError("Run event ids must be unique.")

    first = ordered[0]
    if first.schema_version >= 3:
        if first.parent_run_id is None and first.parent_event_id is not None:
            raise EventStreamInvariantError("A root run cannot have parent_event_id.")
        if first.parent_run_id is not None and first.parent_event_id is None:
            raise EventStreamInvariantError("A follow-up run must link its parent event.")
    for previous, current in pairwise(ordered):
        if current.schema_version >= 3 and current.parent_event_id != previous.id:
            raise EventStreamInvariantError(
                f"Event sequence {current.sequence} must reference sequence "
                f"{previous.sequence} as parent."
            )

    terminal_types = {
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
        EventType.RUN_CANCELLED,
        EventType.RUN_BUDGET_EXHAUSTED,
    }
    terminal_positions = [
        index for index, event in enumerate(ordered) if event.type in terminal_types
    ]
    if terminal_positions and terminal_positions != [len(ordered) - 1]:
        raise EventStreamInvariantError("Run terminal event must occur once and be last.")
    _validate_correlations(ordered)
    return ordered


def _validate_correlations(events: list[AgentEvent]) -> None:
    active_model_call_id: UUID | None = None
    active_route_id: str | None = None
    pending_approval_id: UUID | None = None
    approval_is_paused = False
    session_approvals: set[str] = set()
    pending_steering_ids: set[UUID] = set()
    active_tool_call_ids: set[str] = set()
    active_plan_calls: dict[str, Any] = {}
    committed_plan_calls: set[str] = set()
    retry_source_id: UUID | None = None
    undo_target_id: UUID | None = None
    action_previews: dict[str, str] = {}
    artifacts_by_call: dict[str, list[str]] = defaultdict(list)
    pending_approval_digest: str | None = None
    pending_approval_stage: str | None = None
    pending_human: str | None = None
    for event in events:
        if pending_human is not None and event.type not in {
            EventType.HUMAN_INPUT_RESUMED,
            EventType.RUN_CANCELLED,
            EventType.RUN_BUDGET_EXHAUSTED,
        }:
            raise EventStreamInvariantError("Waiting for human input; model/tools cannot run.")
        if event.type == EventType.HUMAN_INPUT_RESUMED:
            if pending_human is None or event.payload.get("request_event_id") != pending_human:
                raise EventStreamInvariantError(
                    "Human continuation must match its pending request."
                )
            if not isinstance(event.payload.get("output"), str):
                raise EventStreamInvariantError("Human continuation requires a fresh page result.")
            call = event.payload.get("call")
            if not isinstance(call, dict):
                raise EventStreamInvariantError("Human continuation requires its bound page read.")
            call = cast(dict[str, Any], call)
            if (
                call.get("call_id") != f"human-read-{pending_human}"
                or call.get("name") != "browser_render"
            ):
                raise EventStreamInvariantError("Human continuation requires its bound page read.")
            pending_human = None
        if event.type in {EventType.RUN_CANCELLED, EventType.RUN_BUDGET_EXHAUSTED}:
            pending_human = None
        if event.type == EventType.TOOL_COMPLETED and event.payload.get("human_input_request"):
            request = event.payload["human_input_request"]
            if not isinstance(request, dict):
                raise EventStreamInvariantError("Invalid human input request.")
            request = cast(dict[str, Any], request)
            if not isinstance(request.get("request"), dict):
                raise EventStreamInvariantError("Invalid human input request.")
            if request.get("tool_name") != event.payload.get("call", {}).get(
                "name"
            ) or not isinstance(request["request"].get("page_id"), str):
                raise EventStreamInvariantError("Human input request must bind its tool and page.")
            pending_human = str(event.id)
        if event.schema_version >= 17 and (
            (event.type == EventType.ARTIFACT_CREATED) != (event.artifact_id is not None)
        ):
            raise EventStreamInvariantError(
                "artifact_id is required only for artifact.created events."
            )
        if event.type == EventType.RUN_CANCELLED:
            active_model_call_id = None
            pending_approval_id = None
            approval_is_paused = False
        if event.type == EventType.MODEL_STARTED:
            model_call_id = event.model_call_id
            if model_call_id is None:
                if event.schema_version >= 4:
                    raise EventStreamInvariantError("model.started requires model_call_id.")
                model_call_id = legacy_correlation_id("model_call", event.id)
            if active_model_call_id is not None:
                raise EventStreamInvariantError("A model call is already active.")
            active_model_call_id = model_call_id
            active_route_id = None
        elif event.type in {EventType.MODEL_ROUTE_SELECTED, EventType.MODEL_FALLBACK}:
            if active_model_call_id is None or event.model_call_id != active_model_call_id:
                raise EventStreamInvariantError(
                    "Model route event must match the active model call."
                )
            route_id = event.payload.get("route_id")
            if not isinstance(route_id, str) or not route_id:
                raise EventStreamInvariantError("Model route event requires route_id.")
            if event.type == EventType.MODEL_ROUTE_SELECTED:
                if active_route_id is not None:
                    raise EventStreamInvariantError("Model call can select its initial route once.")
            elif active_route_id is None:
                raise EventStreamInvariantError("Model fallback requires an initial route.")
            active_route_id = route_id
        elif event.type in {EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}:
            if event.model_call_id is None and event.schema_version >= 4:
                raise EventStreamInvariantError(f"{event.type.value} requires model_call_id.")
            if active_model_call_id is None:
                if event.schema_version >= 4:
                    raise EventStreamInvariantError("Model result has no matching model.started.")
            elif event.model_call_id is not None and event.model_call_id != active_model_call_id:
                raise EventStreamInvariantError(
                    "Model result does not match the active model call."
                )
            active_model_call_id = None
            active_route_id = None
        elif event.type == EventType.TOOL_ACTION_PREVIEWED:
            raw_call = event.payload.get("call")
            digest = event.payload.get("action_digest")
            if not isinstance(raw_call, dict) or not isinstance(digest, str) or len(digest) != 64:
                raise EventStreamInvariantError("tool.action_previewed requires call and digest.")
            typed_call = cast(dict[str, Any], raw_call)
            action_previews[str(typed_call.get("call_id", ""))] = digest
        elif event.type == EventType.TOOL_APPROVAL_REQUIRED:
            approval_id = event.approval_id
            if approval_id is None:
                if event.schema_version >= 4:
                    raise EventStreamInvariantError("tool.approval_required requires approval_id.")
                approval_id = legacy_correlation_id("approval", event.id)
            if pending_approval_id is not None:
                raise EventStreamInvariantError("A tool approval is already pending.")
            if event.schema_version >= 15:
                raw_call = event.payload.get("call")
                digest = event.payload.get("action_digest")
                stage = event.payload.get("stage")
                typed_call = cast(dict[str, Any], raw_call) if isinstance(raw_call, dict) else {}
                if not typed_call or digest != action_previews.get(
                    str(typed_call.get("call_id", ""))
                ):
                    raise EventStreamInvariantError(
                        "tool.approval_required must match a concrete action preview."
                    )
                if stage not in {"approval", "confirmation"}:
                    raise EventStreamInvariantError("Tool approval stage is invalid.")
                pending_approval_digest = str(digest)
                pending_approval_stage = str(stage)
            pending_approval_id = approval_id
            approval_is_paused = False
        elif event.type == EventType.RUN_PAUSED:
            if pending_approval_id is None:
                raise EventStreamInvariantError("run.paused requires a pending approval.")
            if event.schema_version >= 4 and event.approval_id is None:
                raise EventStreamInvariantError("run.paused requires approval_id.")
            if event.approval_id is not None and event.approval_id != pending_approval_id:
                raise EventStreamInvariantError("run.paused does not match the pending approval.")
            approval_is_paused = True
        elif event.type in {EventType.TOOL_APPROVED, EventType.TOOL_DENIED}:
            if event.approval_id is None:
                if event.type == EventType.TOOL_APPROVED and event.schema_version >= 4:
                    raise EventStreamInvariantError("tool.approved requires approval_id.")
                if pending_approval_id is not None and event.schema_version >= 4:
                    raise EventStreamInvariantError("Approval decision requires approval_id.")
                continue
            if pending_approval_id is None or not approval_is_paused:
                raise EventStreamInvariantError("Approval decision has no paused approval.")
            if event.approval_id != pending_approval_id:
                raise EventStreamInvariantError("Approval decision id does not match.")
            if event.schema_version >= 15 and event.type == EventType.TOOL_APPROVED:
                if event.payload.get("action_digest") != pending_approval_digest:
                    raise EventStreamInvariantError(
                        "Approved action digest does not match preview."
                    )
                if event.payload.get("stage") != pending_approval_stage:
                    raise EventStreamInvariantError("Approved action stage does not match request.")
                if event.payload.get("scope") == ApprovalScope.CONVERSATION_ALL:
                    session_approvals.add(str(event.approval_id))
            pending_approval_id = None
            approval_is_paused = False
            pending_approval_digest = None
            pending_approval_stage = None
        elif event.type == EventType.SESSION_PERMISSION_SET:
            if event.payload.get("source") != "user" or event.payload.get("level") not in {
                level.value for level in SessionPermissionLevel
            }:
                raise EventStreamInvariantError("Invalid session permission decision.")
            source_id = event.payload.get("source_approval_id")
            if source_id is None:
                # Steering may arrive just after run.started and before the preset is recorded.
                if events[0].payload.get("operation", "start") not in {
                    "start",
                    "session_permission",
                } or any(
                    prior.type != EventType.STEERING_REQUESTED
                    for prior in events[1 : event.sequence - 1]
                ):
                    raise EventStreamInvariantError("Unexpected session permission change.")
            elif (
                not isinstance(source_id, str)
                or source_id not in session_approvals
                or event.payload["level"] != SessionPermissionLevel.FULL
            ):
                raise EventStreamInvariantError("Session permission requires its source approval.")
            else:
                session_approvals.remove(source_id)
        elif event.type == EventType.AUTHORIZATION_GRANTED:
            if event.schema_version >= 15:
                if event.payload.get("risk_level") not in {
                    risk.value for risk in RiskLevel if risk.supports_conversation_authorization
                }:
                    raise EventStreamInvariantError(
                        "Conversation authorization is limited to R1/R2 tools."
                    )
                if not isinstance(event.payload.get("source_approval_id"), str):
                    raise EventStreamInvariantError(
                        "authorization.granted requires its source approval."
                    )
        elif event.type == EventType.AUTHORIZATION_REVOKED:
            if not isinstance(event.payload.get("grant_event_id"), str):
                raise EventStreamInvariantError("authorization.revoked requires grant_event_id.")
        elif event.type == EventType.TOOL_STARTED:
            raw_call = event.payload.get("call")
            contract = event.payload.get("contract")
            if not isinstance(raw_call, dict):
                raise EventStreamInvariantError("tool.started requires a call ID.")
            raw_call = cast(dict[str, Any], raw_call)
            if not isinstance(raw_call.get("call_id"), str):
                raise EventStreamInvariantError("tool.started requires a call ID.")
            if event.schema_version >= 14 and not isinstance(contract, dict):
                raise EventStreamInvariantError("tool.started requires a contract snapshot.")
            if event.schema_version >= 14:
                contract = cast(dict[str, Any], contract)
                required_contract_fields = {
                    "name",
                    "version",
                    "risk_level",
                    "side_effect_type",
                    "resource_scopes",
                    "idempotency",
                    "timeout_seconds",
                    "max_concurrency",
                    "retry",
                    "max_result_bytes",
                    "output_schema_sha256",
                }
                if (
                    not required_contract_fields <= contract.keys()
                    or contract.get("name") != raw_call.get("name")
                    or not isinstance(contract.get("version"), str)
                    or not isinstance(contract.get("resource_scopes"), list)
                    or not isinstance(contract.get("output_schema_sha256"), str)
                    or len(str(contract["output_schema_sha256"])) != 64
                ):
                    raise EventStreamInvariantError(
                        "tool.started contains an invalid contract snapshot."
                    )
            active_tool_call_ids.add(str(raw_call["call_id"]))
            if raw_call.get("name") == "update_plan":
                active_plan_calls[str(raw_call["call_id"])] = raw_call
        elif event.type == EventType.PLAN_UPDATED:
            raw_plan_call = event.payload.get("call")
            if not isinstance(raw_plan_call, dict):
                raise EventStreamInvariantError("Plan update requires its source call.")
            plan_call = cast(dict[str, Any], raw_plan_call)
            if (
                plan_call.get("name") != "update_plan"
                or plan_call.get("call_id") not in active_tool_call_ids
                or active_plan_calls.get(str(plan_call.get("call_id"))) != plan_call
                or str(plan_call.get("call_id")) in committed_plan_calls
            ):
                raise EventStreamInvariantError("Plan update must bind an active planning call.")
            committed_plan_calls.add(str(plan_call["call_id"]))
        elif event.type == EventType.TOOL_PROGRESS:
            call_id = event.payload.get("call_id")
            progress = event.payload.get("progress")
            if call_id not in active_tool_call_ids or not isinstance(progress, dict):
                raise EventStreamInvariantError(
                    "tool.progress must reference an active tool execution."
                )
            progress = cast(dict[str, Any], progress)
            completed = progress.get("completed")
            total = progress.get("total")
            if (
                not isinstance(completed, int)
                or completed < 0
                or (total is not None and (not isinstance(total, int) or total < completed))
            ):
                raise EventStreamInvariantError("tool.progress contains invalid counts.")
        elif event.type == EventType.ARTIFACT_CREATED:
            artifact_id = event.artifact_id
            sha256 = event.payload.get("sha256")
            total_bytes = event.payload.get("total_bytes")
            media_type = event.payload.get("media_type")
            filename = event.payload.get("filename")
            source_kind = event.payload.get("source_kind")
            source_call_id = event.payload.get("source_call_id")
            derived_from = event.payload.get("derived_from", [])
            if (
                artifact_id is None
                or not isinstance(sha256, str)
                or artifact_id != f"sha256:{sha256}"
                or len(sha256) != 64
                or not isinstance(total_bytes, int)
                or isinstance(total_bytes, bool)
                or total_bytes < 0
                or not isinstance(media_type, str)
                or not media_type
                or not isinstance(filename, str)
                or not filename
                or "/" in filename
                or "\\" in filename
                or source_kind not in {"tool_result", "workspace_file", "uploaded"}
                or (
                    source_kind in {"tool_result", "workspace_file"}
                    and (
                        not isinstance(source_call_id, str)
                        or source_call_id not in active_tool_call_ids
                    )
                )
                or (source_kind == "uploaded" and source_call_id is not None)
                or (
                    event.schema_version >= 21
                    and (
                        not isinstance(derived_from, list)
                        or any(
                            not _valid_artifact_lineage(item)
                            for item in cast(list[Any], derived_from)
                        )
                    )
                )
            ):
                raise EventStreamInvariantError(
                    "artifact.created requires a valid active tool content reference."
                )
            if isinstance(source_call_id, str):
                artifacts_by_call[source_call_id].append(artifact_id)
        elif event.type in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
            raw_call = event.payload.get("call")
            if isinstance(raw_call, dict):
                raw_call = cast(dict[str, Any], raw_call)
                if isinstance(raw_call.get("call_id"), str):
                    call_id = str(raw_call["call_id"])
                    if event.schema_version >= 17 and event.type == EventType.TOOL_COMPLETED:
                        raw_artifact_ids = event.payload.get("artifact_ids", [])
                        typed_artifact_ids = (
                            cast(list[Any], raw_artifact_ids)
                            if isinstance(raw_artifact_ids, list)
                            else []
                        )
                        if not isinstance(raw_artifact_ids, list) or [
                            str(value) for value in typed_artifact_ids
                        ] != artifacts_by_call.get(call_id, []):
                            raise EventStreamInvariantError(
                                "tool.completed artifact IDs must match creation events."
                            )
                    active_tool_call_ids.discard(call_id)
        elif event.type == EventType.STEERING_REQUESTED:
            if event.schema_version >= 6 and not str(event.payload.get("input", "")).strip():
                raise EventStreamInvariantError("steering.requested requires non-empty input.")
            pending_steering_ids.add(event.id)
        elif event.type == EventType.STEERING_APPLIED:
            raw_ids = event.payload.get("request_event_ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                raise EventStreamInvariantError("steering.applied requires request_event_ids.")
            raw_ids = cast(list[Any], raw_ids)
            try:
                applied_ids = [UUID(str(value)) for value in raw_ids]
            except ValueError as error:
                raise EventStreamInvariantError(
                    "steering.applied contains an invalid request event id."
                ) from error
            if len(set(applied_ids)) != len(applied_ids):
                raise EventStreamInvariantError(
                    "steering.applied cannot repeat a request event id."
                )
            if not set(applied_ids) <= pending_steering_ids:
                raise EventStreamInvariantError(
                    "steering.applied must reference pending steering requests."
                )
            pending_steering_ids.difference_update(applied_ids)
        elif event.type == EventType.RUN_RETRY_STARTED:
            if retry_source_id is not None:
                raise EventStreamInvariantError("Run can declare retry only once.")
            try:
                retry_source_id = UUID(str(event.payload["source_run_id"]))
            except (KeyError, ValueError) as error:
                raise EventStreamInvariantError(
                    "run.retry_started requires source_run_id."
                ) from error
            declared = events[0].payload.get("retry_of_run_id")
            if declared is None or UUID(str(declared)) != retry_source_id:
                raise EventStreamInvariantError(
                    "run.retry_started must match run.started retry_of_run_id."
                )
        elif event.type == EventType.CONVERSATION_UNDO_APPLIED:
            if undo_target_id is not None:
                raise EventStreamInvariantError("Run can apply undo only once.")
            try:
                undo_target_id = UUID(str(event.payload["target_run_id"]))
            except (KeyError, ValueError) as error:
                raise EventStreamInvariantError(
                    "conversation.undo_applied requires target_run_id."
                ) from error
            declared = events[0].payload.get("undo_of_run_id")
            if declared is None or UUID(str(declared)) != undo_target_id:
                raise EventStreamInvariantError(
                    "conversation.undo_applied must match run.started undo_of_run_id."
                )
        elif (
            event.type
            in {
                EventType.CONTEXT_COMPACTED,
                EventType.CONVERSATION_CONTEXT_COMPACTED,
            }
            and event.schema_version >= 12
        ):
            source = event.payload.get("source")
            replacement = event.payload.get("replacement")
            if not isinstance(source, dict):
                raise EventStreamInvariantError(
                    "context.compacted must prove its source contains no summary."
                )
            source = cast(dict[str, Any], source)
            rolling_v2 = event.payload.get("strategy") == "rolling_summary_v2"
            if source.get("contains_summary") is not False and not (
                rolling_v2 and source.get("contains_summary") is True
            ):
                raise EventStreamInvariantError(
                    "context.compacted must prove its source contains no summary."
                )
            fingerprint = source.get("sha256")
            if not isinstance(fingerprint, str) or len(fingerprint) != 64:
                raise EventStreamInvariantError("context.compacted requires a source fingerprint.")
            if event.type == EventType.CONVERSATION_CONTEXT_COMPACTED:
                source_ids = source.get("message_event_ids")
                if not isinstance(source_ids, list) or not source_ids:
                    raise EventStreamInvariantError(
                        "context.conversation_compacted requires raw message source IDs."
                    )
                source_ids = cast(list[Any], source_ids)
                if event.payload.get("scope") != "conversation" or source.get(
                    "message_count"
                ) != len(source_ids):
                    raise EventStreamInvariantError(
                        "context.conversation_compacted requires raw message source IDs."
                    )
            if (
                event.payload.get("trust_level") != "structure_validated_untrusted"
                or event.payload.get("nesting_depth") != 1
            ):
                raise EventStreamInvariantError(
                    "context.compacted requires explicit untrusted non-nested semantics."
                )
            if not isinstance(replacement, dict):
                raise EventStreamInvariantError(
                    "context.compacted replacement cannot carry system authority."
                )
            replacement = cast(dict[str, Any], replacement)
            if (
                replacement.get("role") != "user"
                or replacement.get("context_origin") != "compacted_summary"
                or replacement.get("context_trust") != "structure_validated_untrusted"
            ):
                raise EventStreamInvariantError(
                    "context.compacted replacement cannot carry system authority."
                )
        elif event.type == EventType.CONTEXT_WINDOW_SELECTED and event.schema_version >= 13:
            counts = (
                event.payload.get("prior_items_available"),
                event.payload.get("prior_items_selected"),
                event.payload.get("summary_segments_selected"),
                event.payload.get("raw_messages_selected"),
                event.payload.get("dropped_items"),
            )
            if event.payload.get("strategy") not in {
                "segmented_summary_recent_raw_v1",
                "budgeted_context_v2",
            } or any(not isinstance(value, int) or value < 0 for value in counts):
                raise EventStreamInvariantError(
                    "context.window_selected requires consistent bounded item counts."
                )
            available, selected, summaries, raw, dropped = cast(
                tuple[int, int, int, int, int], counts
            )
            if selected != summaries + raw or available != selected + dropped:
                raise EventStreamInvariantError(
                    "context.window_selected requires consistent bounded item counts."
                )
        elif event.type == EventType.RUN_BUDGET_EXHAUSTED and event.schema_version >= 9:
            if event.payload.get("dimension") not in {
                "turns",
                "total_tokens",
                "output_tokens_per_call",
                "wall_time_seconds",
                "cost_usd",
                "reasoning_capability",
                "prompt_cache_capability",
                "repeated_tool_calls",
                "context_window",
                "summary_context_window",
                "tool_result_batch",
            }:
                raise EventStreamInvariantError(
                    "run.budget_exhausted requires a supported dimension."
                )
            limit = event.payload.get("limit")
            observed = event.payload.get("observed")
            if (
                not isinstance(limit, (int, float))
                or isinstance(limit, bool)
                or not isfinite(limit)
                or limit <= 0
                or not isinstance(observed, (int, float))
                or isinstance(observed, bool)
                or not isfinite(observed)
                or observed < 0
            ):
                raise EventStreamInvariantError(
                    "run.budget_exhausted requires non-negative observed and positive limit."
                )

        if event.type in {
            EventType.RUN_COMPLETED,
            EventType.RUN_FAILED,
            EventType.RUN_BUDGET_EXHAUSTED,
        }:
            if active_model_call_id is not None:
                raise EventStreamInvariantError("Terminal run cannot leave a model call active.")
            if pending_approval_id is not None:
                raise EventStreamInvariantError("Terminal run cannot leave an approval pending.")
            if active_tool_call_ids:
                raise EventStreamInvariantError(
                    "Terminal run cannot leave a tool execution active."
                )
            if event.type == EventType.RUN_COMPLETED and pending_steering_ids:
                raise EventStreamInvariantError(
                    "Completed run cannot leave steering requests pending."
                )

    operation = str(events[0].payload.get("operation", "start"))
    is_terminal = events[-1].type in {
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
        EventType.RUN_CANCELLED,
        EventType.RUN_BUDGET_EXHAUSTED,
    }
    if is_terminal and operation == "retry" and retry_source_id is None:
        raise EventStreamInvariantError("Retry run must contain run.retry_started.")
    if is_terminal and operation == "undo" and undo_target_id is None:
        raise EventStreamInvariantError("Undo run must contain conversation.undo_applied.")
    if retry_source_id is not None and operation != "retry":
        raise EventStreamInvariantError("run.retry_started requires retry operation.")
    if undo_target_id is not None and operation != "undo":
        raise EventStreamInvariantError("conversation.undo_applied requires undo operation.")


def validate_conversation_events(events: Iterable[AgentEvent]) -> list[AgentEvent]:
    """校验 Conversation 内 Run 级因果链接, 返回输入事件副本。"""

    copied = list(events)
    by_run: dict[UUID, list[AgentEvent]] = defaultdict(list)
    for event in copied:
        by_run[event.run_id].append(event)
    if len({event.id for event in copied}) != len(copied):
        raise EventStreamInvariantError("Conversation event ids must be unique.")
    ordered_by_run = {
        run_id: validate_run_events(run_events) for run_id, run_events in by_run.items()
    }
    starts = [run_events[0] for run_events in ordered_by_run.values() if run_events]
    start_by_run = {start.run_id: start for start in starts}
    child_counts = Counter(start.parent_run_id for start in starts if start.parent_run_id)
    if any(count > 1 for count in child_counts.values()):
        raise EventStreamInvariantError("Conversation cannot branch from one parent run.")
    for start in starts:
        if start.parent_run_id is None or start.schema_version < 3:
            continue
        parent_events = ordered_by_run.get(start.parent_run_id)
        if not parent_events:
            raise EventStreamInvariantError("Follow-up references a missing parent run.")
        if start.parent_event_id != parent_events[-1].id:
            raise EventStreamInvariantError(
                "Follow-up parent_event_id must reference the parent run's latest event."
            )
    event_by_id = {event.id: event for event in copied}
    for run_events in ordered_by_run.values():
        ancestor_run_ids: set[UUID] = set()
        ancestor_id = run_events[0].parent_run_id
        while ancestor_id is not None:
            ancestor_run_ids.add(ancestor_id)
            ancestor = start_by_run.get(ancestor_id)
            ancestor_id = ancestor.parent_run_id if ancestor is not None else None
        for event in run_events:
            if event.type != EventType.CONVERSATION_CONTEXT_COMPACTED or event.schema_version < 13:
                continue
            source = cast(dict[str, Any], event.payload["source"])
            raw_ids = cast(list[Any], source["message_event_ids"])
            canonical_sources: list[dict[str, str]] = []
            for raw_id in raw_ids:
                source_id = UUID(str(raw_id))
                source_event = event_by_id.get(source_id)
                if source_event is None or source_event.run_id not in ancestor_run_ids:
                    raise EventStreamInvariantError(
                        "Conversation context source must be an ancestor message event."
                    )
                if source_event.type == EventType.RUN_STARTED:
                    role = "user"
                    content = str(source_event.payload.get("input", ""))
                elif source_event.type == EventType.MESSAGE_COMPLETED:
                    role = str(source_event.payload.get("role", "assistant"))
                    content = str(source_event.payload.get("content", ""))
                elif source_event.type == EventType.STEERING_REQUESTED:
                    role = "user"
                    content = str(source_event.payload.get("input", ""))
                else:
                    raise EventStreamInvariantError(
                        "Conversation context source cannot reference a summary or control event."
                    )
                if role not in {"user", "assistant"}:
                    raise EventStreamInvariantError(
                        "Conversation context source requires a user or assistant message."
                    )
                canonical_sources.append(
                    {"event_id": str(source_id), "role": role, "content": content}
                )
            fingerprint = hashlib.sha256(
                json.dumps(
                    canonical_sources,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if fingerprint != source["sha256"]:
                raise EventStreamInvariantError(
                    "Conversation context source fingerprint does not match raw messages."
                )
    undone_targets: set[UUID] = set()
    for current_run_id, run_events in ordered_by_run.items():
        start = run_events[0]
        operation = str(start.payload.get("operation", "start"))
        if operation == "retry":
            try:
                source_run_id = UUID(str(start.payload["retry_of_run_id"]))
            except (KeyError, ValueError) as error:
                raise EventStreamInvariantError(
                    "Retry run must declare retry_of_run_id."
                ) from error
            if source_run_id != start.parent_run_id or source_run_id not in start_by_run:
                raise EventStreamInvariantError("Retry run must be a child of its source run.")
        if operation not in CONTROL_RUN_OPERATIONS:
            continue
        applied = next(
            (event for event in run_events if event.type == EventType.CONVERSATION_UNDO_APPLIED),
            None,
        )
        if applied is None:
            continue
        target_run_id = UUID(str(applied.payload["target_run_id"]))
        ancestors: set[UUID] = set()
        ancestor_id = start.parent_run_id
        while ancestor_id is not None:
            ancestors.add(ancestor_id)
            ancestor_start = start_by_run.get(ancestor_id)
            if ancestor_start is None:
                raise EventStreamInvariantError(
                    "Undo run references a missing conversation ancestor."
                )
            ancestor_id = ancestor_start.parent_run_id
        if target_run_id == current_run_id or target_run_id not in ancestors:
            raise EventStreamInvariantError("Undo target must be an earlier conversation run.")
        if target_run_id in undone_targets:
            raise EventStreamInvariantError("Conversation run cannot be undone twice.")
        target_events = ordered_by_run[target_run_id]
        if any(event.type == EventType.TOOL_STARTED for event in target_events):
            raise EventStreamInvariantError("Run with tool execution cannot be context-undone.")
        undone_targets.add(target_run_id)
    return copied
