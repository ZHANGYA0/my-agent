"""Keep provenance across summaries; never rehydrate or rerun original tools."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any, Literal, cast
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from my_agent.context.media import image_recovery_locations
from my_agent.context.protocol import TokenEstimator
from my_agent.domain.context_recovery import ToolResultRecoveryEntry, ToolResultRecoveryManifest
from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import ModelInputItem

RECOVERY_REF = re.compile(
    r"^context-recovery://(?P<run>[0-9a-fA-F-]{36})/(?P<manifest>[0-9a-fA-F-]{36})$"
)
_EVENT_REF = re.compile(r"^tool-event://(?P<run>[0-9a-fA-F-]{36})/(?P<call>.+)$")
_STORED_REF = re.compile(r"^tool-result://(?P<run>[0-9a-fA-F-]{36})/[0-9a-f]{64}$")
_COMPACTIONS = {EventType.CONTEXT_COMPACTED, EventType.CONVERSATION_CONTEXT_COMPACTED}
_RESULTS = {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED, EventType.HUMAN_INPUT_RESUMED}
REREAD_GUIDANCE = (
    "Verify details via tool_result_read or tool_result_search. Rerun only for current state."
)
SUMMARY_GUIDANCE = (
    "Original output removed from context. Summary is for reference only. " + REREAD_GUIDANCE
)
RECOVERY_NOTICE = (
    "Historical tool-result messages below were replaced by a summary. The summary does not "
    "guarantee every step, condition, parameter, code detail or piece of evidence. If upcoming "
    "work depends on exact instructions or content, read/search the saved result as needed; "
    "irrelevant results need not be reloaded. Read the saved result rather than rerunning the "
    "original action. A saved result is historical; read the file/source again for current state. "
    "For images, result text does not restore pixels; use the image viewing tools."
)


def manifest_from_events(ref: str, events: list[AgentEvent]) -> ToolResultRecoveryManifest:
    match = RECOVERY_REF.fullmatch(ref)
    if match is None:
        raise ValueError("Invalid context recovery reference.")
    run_id, manifest_id = UUID(match["run"]), UUID(match["manifest"])
    for event in events:
        if event.run_id != run_id or event.type not in _COMPACTIONS:
            continue
        data = _mapping(event.payload.get("recovery_manifest"))
        if data.get("manifest_id") != str(manifest_id):
            continue
        manifest = ToolResultRecoveryManifest.model_validate(data)
        if manifest.run_id != run_id:
            raise ValueError("Context recovery manifest belongs to another run.")
        return manifest
    raise FileNotFoundError("Committed context recovery manifest was not found.")


def manifest_text(manifest: ToolResultRecoveryManifest) -> str:
    """One entry per line makes the existing line/cursor and search tools useful."""
    rows: list[dict[str, object]] = [
        {"version": manifest.version, "ref": manifest.ref, "count": len(manifest.entries)}
    ]
    rows.extend(entry.reading_entry() for entry in manifest.entries)
    return "\n".join(json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows)


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _object(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
        return _mapping(value)
    except (ValueError, RecursionError):
        return {}


def event_owns_stored_ref(event: AgentEvent, ref: str) -> bool:
    """Only captured artifacts and command streams grant stored-result access."""
    if event.type not in {EventType.TOOL_COMPLETED, EventType.TOOL_FAILED}:
        return False
    output = _object(str(event.payload.get("output", "")))
    digest = ref.rsplit("/", 1)[-1]
    if output.get("result_ref") == ref and f"sha256:{digest}" in event.payload.get(
        "artifact_ids", []
    ):
        return True
    return _mapping(event.payload.get("call")).get("name") in {
        "run_command",
        "run_high_risk_command",
    } and ref in (output.get("stdout_ref"), output.get("stderr_ref"))


def source_labels(
    name: str,
    arguments: dict[str, Any],
    output: dict[str, Any],
) -> dict[str, str]:
    """Bounded labels shared by history compaction and model-view cleanup."""
    source: dict[str, str] = {}
    for key in ("path", "url", "page", "source_sha256"):
        value = output.get(key, arguments.get(key))
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            if key == "url":
                try:
                    url = urlsplit(str(value))
                    # Credentials/query tokens belong to saved output, never index labels.
                    value = urlunsplit(
                        (url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", "")
                    )
                except ValueError:
                    continue
            source[key] = str(value)[:320]
    if name == "skill_read":
        skill = arguments.get("name", output.get("name"))
        if isinstance(skill, str):
            source["skill"] = skill[:64]
        digest = output.get("sha256")
        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            source["source_sha256"] = digest
    return source


def _entry(event: AgentEvent) -> ToolResultRecoveryEntry:
    call = _mapping(event.payload["call"])
    name, call_id = str(call["name"]), str(call["call_id"])
    raw = str(event.payload.get("output", ""))
    output = _object(raw)
    arguments = _mapping(call.get("arguments"))
    source = source_labels(name, arguments, output)
    streams = {
        key: output[key]
        for key in ("stdout_ref", "stderr_ref")
        if isinstance(output.get(key), str) and _STORED_REF.fullmatch(output[key])
    }
    status: Literal["complete", "partial", "unavailable"] = (
        "partial"
        if (
            output.get("source_truncated")
            or output.get("truncated")
            or (output.get("capture_error") and event.payload.get("output_format") != "complete-v1")
        )
        else "complete"
    )
    if (
        event.payload.get("output_format") != "complete-v1"
        and output.get("truncated")
        and not output.get("result_ref")
        and not streams
    ):
        status = "unavailable"
    item = ModelInputItem.tool_result(
        call_id, name, raw, is_error=event.type == EventType.TOOL_FAILED
    )
    return ToolResultRecoveryEntry(
        result_ref=f"tool-event://{event.run_id}/{call_id}",
        source_run_id=event.run_id,
        call_id=call_id,
        tool_name=name,
        source_status=(
            "failed"
            if event.type == EventType.TOOL_FAILED or event.payload.get("is_error")
            else "completed"
        ),
        source=source,
        result_sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        capture_status=status,
        stream_refs=streams,
        image_locations=image_recovery_locations(item),
    )


async def collect_manifest(
    items: list[ModelInputItem],
    run_id: UUID,
    load_events: Callable[[UUID], Awaitable[list[AgentEvent]]],
) -> ToolResultRecoveryManifest | None:
    cache: dict[UUID, list[AgentEvent]] = {}
    entries: dict[str, ToolResultRecoveryEntry] = {}

    async def events(source_run: UUID) -> list[AgentEvent]:
        if source_run not in cache:
            cache[source_run] = await load_events(source_run)
        return cache[source_run]

    def merge(entry: ToolResultRecoveryEntry) -> None:
        previous = entries.pop(entry.result_ref, None)
        if previous:
            entry = entry.model_copy(
                update={
                    "read_ranges": list(dict.fromkeys([*previous.read_ranges, *entry.read_ranges]))
                }
            )
        entries[entry.result_ref] = entry

    async def inherit(ref: str) -> None:
        match = RECOVERY_REF.fullmatch(ref)
        if match is None:
            raise ValueError("Invalid recovery metadata in history.")
        manifest = manifest_from_events(ref, await events(UUID(match["run"])))
        for entry in manifest.entries:
            merge(entry)

    async def resolve(event: AgentEvent) -> None:
        """Chase saved pages to their business source, including index pages."""
        seen: set[tuple[UUID, str]] = set()
        ranges: list[tuple[str, int, int]] = []
        for _ in range(64):
            call = _mapping(event.payload["call"])
            identity = (event.run_id, str(call["call_id"]))
            if identity in seen:
                raise ValueError("Cyclic tool-result recovery source chain.")
            seen.add(identity)
            target = _mapping(call.get("arguments")).get("ref")
            successful = event.type != EventType.TOOL_FAILED and not event.payload.get("is_error")
            if call["name"] in {"tool_result_read", "tool_result_search"} and successful:
                if isinstance(target, str) and RECOVERY_REF.fullmatch(target):
                    await inherit(target)
                    return  # Index page ranges are not business-source read ranges.
                match = _EVENT_REF.fullmatch(target) if isinstance(target, str) else None
                stored = _STORED_REF.fullmatch(target) if isinstance(target, str) else None
                source_match = match or stored
                if source_match:
                    candidates = await events(UUID(source_match["run"]))
                    original = next(
                        (
                            e
                            for e in candidates
                            if e.type in _RESULTS
                            and (
                                (
                                    match is not None
                                    and _mapping(e.payload.get("call")).get("call_id")
                                    == match["call"]
                                )
                                or (stored is not None and event_owns_stored_ref(e, str(target)))
                            )
                        ),
                        None,
                    )
                    if original is not None:
                        page = _object(str(event.payload.get("output", "")))
                        start, end = page.get("start_line"), page.get("end_line")
                        if type(start) is int and type(end) is int:
                            ranges.append((str(target), start, end))
                        event = original
                        continue
            entry = _entry(event)
            entry.read_ranges = list(dict.fromkeys(ranges))
            merge(entry)
            return
        raise ValueError("Tool-result recovery source chain exceeds 64 links.")

    for item in items:
        if item.context_recovery_ref:
            await inherit(item.context_recovery_ref)
        if item.kind != "tool_result" or not item.call_id:
            continue
        source_run = item.source_run_id or run_id
        event = next(
            (
                e
                for e in await events(source_run)
                if e.type in _RESULTS
                and isinstance(e.payload.get("call"), dict)
                and e.payload["call"].get("call_id") == item.call_id
            ),
            None,
        )
        if event is None:
            # Never invent a recovery entry for a synthetic/unpersisted observation.
            continue
        await resolve(event)
    if not entries:
        return None
    return ToolResultRecoveryManifest(run_id=run_id, entries=list(entries.values()))


def attach_notice(
    replacement: ModelInputItem,
    manifest: ToolResultRecoveryManifest,
    estimator: TokenEstimator,
    max_tokens: int,
) -> tuple[ModelInputItem, dict[str, int | str]]:
    """Bound the entire notice, including the local pointer; full index stays in events."""
    header = (
        "\n\nTool-result recovery sources:\n"
        + RECOVERY_NOTICE
        + f"\nFull source index ({len(manifest.entries)} results): "
        + f"tool_result_read(ref={json.dumps(manifest.ref)}); "
        + "tool_result_search(ref=<same index>, query=<keyword>).\n"
    )
    rows: list[str] = []

    def render() -> str:
        return header + f"Source preview: {len(rows)}/{len(manifest.entries)}\n" + "\n".join(rows)

    def cost() -> int:
        item = ModelInputItem.message("user", render()).model_copy(
            update={"context_recovery_ref": manifest.ref}
        )
        return estimator.estimate_items([item])

    if cost() > max_tokens:
        raise ValueError("Context cannot hold the tool-result recovery index entry point.")
    for entry in reversed(manifest.entries):
        rows.append(
            json.dumps(
                {
                    "tool": entry.tool_name,
                    "source": entry.source,
                    "status": entry.source_status,
                    "capture": entry.capture_status,
                    "result_ref": entry.result_ref,
                },
                ensure_ascii=False,
            )
        )
        if cost() > max_tokens:
            rows.pop()
            break
    notice = render()
    return replacement.model_copy(
        update={
            "content": (replacement.content or "") + notice,
            "context_recovery_ref": manifest.ref,
        }
    ), {
        "version": manifest.version,
        "entry_count": len(manifest.entries),
        "preview_count": len(rows),
        "estimated_notice_tokens": cost(),
        "ref": manifest.ref,
    }
