"""Versioned provenance for tool results replaced by a history summary."""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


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
    stream_refs: dict[str, str] = Field(default_factory=dict)
    image_locations: list[dict[str, object]] = Field(default_factory=list[dict[str, object]])
    # Coordinates belong to the target's readable view (event vs stdout/stderr may differ).
    read_ranges: list[tuple[str, int, int]] = Field(default_factory=list[tuple[str, int, int]])

    def reading_entry(self) -> dict[str, object]:
        result: dict[str, object] = self.model_dump(mode="json")
        if self.capture_status != "unavailable":
            result["read"] = {"tool": "tool_result_read", "arguments": {"ref": self.result_ref}}
            result["search"] = {
                "tool": "tool_result_search",
                "arguments": {"ref": self.result_ref, "query": "<keyword>"},
            }
        return result


class ToolResultRecoveryManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal["tool-result-recovery-v1"] = "tool-result-recovery-v1"
    manifest_id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    entries: list[ToolResultRecoveryEntry]

    @property
    def ref(self) -> str:
        return f"context-recovery://{self.run_id}/{self.manifest_id}"
