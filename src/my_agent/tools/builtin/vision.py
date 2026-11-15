"""Bounded, approval-gated image observations from a separate vision model."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from threading import Lock
from typing import Any, cast

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.models.defaults import VOLCENGINE_AGENT_PLAN_BASE_URL
from my_agent.observability.api_capture import ApiCaptureStore
from my_agent.observability.http_capture import capture_sync_client
from my_agent.tools.builtin.files import read_bytes_bounded, resolve_workspace_path
from my_agent.tools.builtin.images import ViewImageTool
from my_agent.tools.protocol import ToolExecutionContext

_VISION_MODEL = "doubao-seed-2.1-pro"
_MAX_QUESTION_CHARS = 1_000
_MAX_OBSERVATION_CHARS = 16_000


class AnalyzeImageTool:
    """Ask a vision model for observations, never for the task's final answer."""

    def __init__(
        self, api_key: str, *, client: Any | None = None, api_capture: ApiCaptureStore | None = None
    ) -> None:
        self._client: Any = client
        self._api_key = api_key
        self._api_capture = api_capture
        self._client_lock = Lock()

    def _get_client(self) -> Any:
        with self._client_lock:
            if self._client is not None:
                return self._client
            from arkruntime import Ark  # pyright: ignore[reportMissingTypeStubs]

            self._client = Ark(
                api_key=self._api_key,
                base_url=VOLCENGINE_AGENT_PLAN_BASE_URL,
                http_client=(
                    capture_sync_client(
                        self._api_capture,
                        provider="volcengine-vision",
                        timeout=600,
                        follow_redirects=True,
                    )
                    if self._api_capture is not None
                    else None
                ),
            )
            return self._client

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="analyze_image",
            description=(
                "Get an independent factual transcription of a workspace PNG, JPEG, or WebP "
                "image using a vision model. Useful when a diagram, chart, screenshot, or "
                "rotated image is hard to read. Ask for observable text, objects, positions, "
                "and orientation; do not ask it to solve the user's task. Its observations "
                "may be wrong, so compare them with view_image and other evidence. Sends "
                "the selected image to Volcengine and requires approval."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1},
                    "question": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": _MAX_QUESTION_CHARS,
                    },
                },
                "required": ["path", "question"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "total_bytes": {"type": "integer", "minimum": 1},
                    "model": {"const": _VISION_MODEL},
                    "observations": {"type": "string"},
                },
                "required": ["path", "sha256", "total_bytes", "model", "observations"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["workspace:read", "network:http:read", "secret:reference"],
            timeout_seconds=90,
            max_concurrency=2,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._execute_sync, arguments, context)

    def _execute_sync(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        requested = str(arguments["path"])
        question = str(arguments["question"]).strip()
        if not question or len(question) > _MAX_QUESTION_CHARS:
            raise ValueError("Image question must contain 1 to 1000 characters.")
        description = ViewImageTool.describe_image({"path": requested}, context)
        image = cast(dict[str, Any], description["image_input"])
        target = resolve_workspace_path(context.workspace, requested)
        raw = read_bytes_bounded(target, 10 * 1024 * 1024, "Image exceeds 10 MiB limit.")
        if hashlib.sha256(raw).hexdigest() != image["sha256"]:
            raise ValueError("Image changed during analysis; call the tool again.")
        response: Any = self._get_client().responses.create(
            model=_VISION_MODEL,
            input=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "Observe the attached image. Answer this visual observation "
                                "question without solving any downstream task: "
                                + question
                                + "\nState uncertainty rather than inventing details."
                            ),
                        },
                        {
                            "type": "input_image",
                            "image_url": (
                                f"data:{image['media_type']};base64,"
                                + base64.b64encode(raw).decode("ascii")
                            ),
                            "detail": "high",
                        },
                    ],
                }
            ],
            reasoning={"effort": "minimal"},
            max_output_tokens=4_096,
        )
        observations = _output_text(response)
        if not observations:
            raise RuntimeError("Vision model returned no observations.")
        return {
            "path": requested,
            "sha256": image["sha256"],
            "total_bytes": len(raw),
            "model": _VISION_MODEL,
            "observations": observations[:_MAX_OBSERVATION_CHARS],
        }


def _output_text(response: Any) -> str:
    if str(getattr(response, "status", "")).casefold().split(".")[-1] != "completed":
        raise RuntimeError("Vision analysis did not complete.")
    pieces: list[str] = []
    for item in cast(list[Any], getattr(response, "output", [])):
        if getattr(item, "type", None) != "message":
            continue
        for part in cast(list[Any], getattr(item, "content", [])):
            if getattr(part, "type", None) == "output_text":
                pieces.append(str(getattr(part, "text", "")))
    return "\n".join(pieces).strip()
