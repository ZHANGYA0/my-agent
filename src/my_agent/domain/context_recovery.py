"""Versioned provenance for tool results replaced by a history summary."""

from __future__ import annotations

from typing import Any, Literal, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from my_agent.domain.events import AgentEvent, EventType
from my_agent.domain.models import REFERENCE_TOOLS


def reference_target(event: AgentEvent) -> str | None:
    """Only successful reference operations delegate to another result."""
    if event.type != EventType.TOOL_COMPLETED or event.payload.get("is_error"):
        return None
    call = event.payload.get("call")
    if not isinstance(call, dict):
        return None
    call = cast(dict[str, Any], call)
    contract = event.payload.get("contract")
    mode = cast(dict[str, Any], contract).get("result_mode") if isinstance(contract, dict) else None
    if mode != "reference" and (mode is not None or call.get("name") not in REFERENCE_TOOLS):
        return None
    args = call.get("arguments")
    target = cast(dict[str, Any], args).get("ref") if isinstance(args, dict) else None
    return target if isinstance(target, str) else None


def saved_fields(
    ref: str,
    total_lines: int,
    total_chars: int,
    *,
    span: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Coordinates within a saved readable result, independent of the source file."""
    if span is None:
        span = {
            "start_line": 1 if total_lines else None,
            "end_line": total_lines or None,
            "returned_chars": total_chars,
            "has_more": False,
            "next_start_line": None,
        }
    return {
        "saved_result": {"ref": ref, "total_lines": total_lines, "total_chars": total_chars},
        "range_in_saved_result": span,
    }


def source_fields(tool_name: str, labels: dict[str, str]) -> dict[str, object]:
    """Show file coordinates separately while retaining versioned manifest storage."""
    if tool_name != "read_text_file":
        return {"source": labels} if labels else {}
    file: dict[str, object] = {}
    result: dict[str, object] = {"source_file": file}
    if "path" in labels:
        file["path"] = labels["path"]
    for key in ("total_lines", "total_chars"):
        if key in labels:
            file[key] = int(labels[key])
    if "has_more" in labels or "start_line" in labels:
        span: dict[str, object] = {
            key: int(labels[key]) if key in labels else None
            for key in ("start_line", "end_line", "next_start_line")
        }
        span["has_more"] = labels.get("has_more") == "true" or "next_start_line" in labels
        if "returned_chars" in labels:
            span["returned_chars"] = int(labels["returned_chars"])
        result["range_in_source_file"] = span
    return result


class ToolResultRecoveryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_ref: str
    source_run_id: UUID
    call_id: str
    tool_name: str
    source_status: Literal["completed", "failed"]
    source: dict[str, str] = Field(default_factory=dict)
    result_sha256: str
    capture_status: Literal["complete", "partial", "unavailable"] = "complete"
    description: str | None = None
    summary: str | None = None
    summary_scope: Literal["partial"] | None = None
    stream_refs: dict[str, str] = Field(default_factory=dict)
    image_locations: list[dict[str, object]] = Field(default_factory=list[dict[str, object]])
    # Coordinates belong to the target's readable view (event vs stdout/stderr may differ).
    read_ranges: list[tuple[str, int, int]] = Field(default_factory=list[tuple[str, int, int]])

    # Bounded access descriptors only, never copies of page or search bodies.
    accesses: list[dict[str, object]] = Field(default_factory=list[dict[str, object]])

    def source_metadata(self) -> dict[str, object]:
        fields = source_fields(self.tool_name, self.source)
        if self.tool_name == "read_text_file" and "returned_chars" in self.source:
            total = (
                int(self.source["end_line"]) - int(self.source["start_line"]) + 1
                if "end_line" in self.source and "start_line" in self.source
                else 0
            )
            fields.update(saved_fields(self.result_ref, total, int(self.source["returned_chars"])))
        return fields

    def index_row(self, *, preview: bool = False) -> dict[str, object]:
        """Expose source and coverage without replaying access history or duplicate sizes."""
        fields = self.source_metadata()
        row: dict[str, object] = {"tool_name": self.tool_name, "result_ref": self.result_ref}
        if "source_file" in fields:
            if preview:
                row["path"] = self.source.get("path")
            else:
                row["source_file"] = fields["source_file"]
            if "range_in_source_file" in fields:
                row["range_in_source_file"] = fields["range_in_source_file"]
        elif self.source:
            row["source"] = self.source
        if self.source_status != "completed" or not preview:
            row["status"] = self.source_status
        if self.capture_status != "complete":
            row["capture"] = self.capture_status
        if self.stream_refs:
            row["stream_refs"] = self.stream_refs
        if self.image_locations:
            row["image_locations"] = self.image_locations
        if self.description and self.summary:
            row["description"] = self.description
            if not preview:
                row["summary"] = self.summary
            if self.summary_scope:
                row["summary_scope"] = self.summary_scope
        elif not preview:
            row["summary_available"] = False
        return row

    def reading_entry(self) -> dict[str, object]:
        result: dict[str, object] = self.model_dump(
            mode="json",
            exclude={"description", "summary", "summary_scope"},
        )
        if not self.accesses:
            result.pop("accesses")
        else:
            # Adapt historical manifests for display without changing persisted events.
            for access in cast(list[dict[str, object]], result["accesses"]):
                for old, new in (
                    ("read_range", "range_in_source_file"),
                    ("result_range", "range_in_saved_result"),
                ):
                    if old in access:
                        access[new] = access.pop(old)
        if self.tool_name == "read_text_file":
            result.pop("source")
            result.update(self.source_metadata())
        if self.capture_status != "unavailable":
            result["read"] = {"tool": "tool_result_read", "arguments": {"ref": self.result_ref}}
            result["search"] = {
                "tool": "tool_result_search",
                "arguments": {"ref": self.result_ref, "query": "<keyword>"},
            }
        return result


class ToolResultRecoveryManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal["tool-result-recovery-v1", "tool-result-recovery-v2"] = (
        "tool-result-recovery-v1"
    )
    manifest_id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    entries: list[ToolResultRecoveryEntry]

    @property
    def ref(self) -> str:
        return f"context-recovery://{self.run_id}/{self.manifest_id}"
