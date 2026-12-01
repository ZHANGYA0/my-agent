"""Bounded, provider-independent task plans. Status is a model claim, not a grade."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    title: str = Field(min_length=1, max_length=500)
    done_when: str = Field(min_length=1, max_length=1_000)
    status: Literal["pending", "in_progress", "blocked", "completed", "cancelled"]
    note: str | None = Field(default=None, max_length=1_000)

    @model_validator(mode="after")
    def nonblank(self) -> PlanStep:
        if not self.title.strip() or not self.done_when.strip():
            raise ValueError("Step title and completion condition must not be blank.")
        if self.status in {"blocked", "cancelled"} and not (self.note or "").strip():
            raise ValueError("Blocked or cancelled steps require an explanatory note.")
        return self


class PlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=0)
    objective: str = Field(min_length=1, max_length=2_000)
    reason: str = Field(min_length=1, max_length=1_000)
    steps: list[PlanStep] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_list(self) -> PlanUpdate:
        if not self.objective.strip() or not self.reason.strip():
            raise ValueError("Objective and reason must not be blank.")
        if len({step.id for step in self.steps}) != len(self.steps):
            raise ValueError("Step IDs must be unique.")
        if sum(step.status == "in_progress" for step in self.steps) > 1:
            raise ValueError("At most one step can be in progress.")
        if len(self.model_dump_json().encode("utf-8")) > 24 * 1024:
            raise ValueError("Plan update exceeds 24 KiB.")
        return self


class PlanSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = 1
    revision: int = Field(ge=1)
    objective: str
    steps: list[PlanStep]
    updated_sequence: int = Field(ge=1)

    def same_content(self, update: PlanUpdate) -> bool:
        return self.objective == update.objective and self.steps == update.steps


class PlanningPolicy(BaseModel):
    """Creation-time contract; missing policy means the feature stays off on recovery."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal["task-planning-v1"] = "task-planning-v1"
    context_mode: Literal["full_every_model_call"] = "full_every_model_call"
    max_steps: Literal[20] = 20
    max_bytes: Literal[24576] = 24576
    max_view_tokens: Literal[2048] = 2048
    tool_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    prompt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_guidance_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def check_transition(current: PlanSnapshot | None, update: PlanUpdate) -> None:
    """Do not silently drop unfinished work; terminal items remain in the event history."""
    kept = {step.id for step in update.steps}
    if current and any(
        step.id not in kept and step.status not in {"completed", "cancelled"}
        for step in current.steps
    ):
        raise ValueError("Unfinished steps cannot be omitted; complete, cancel or retain them.")


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
