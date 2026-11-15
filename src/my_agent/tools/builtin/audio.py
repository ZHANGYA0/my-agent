"""Separate, bounded audio transcription through Volcengine Agent Plan."""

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
from my_agent.tools.protocol import ToolExecutionContext

_MAX_AUDIO_BYTES = 10 * 1024 * 1024
_MEDIA_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4"}
_TRANSCRIPTION_MODEL = "doubao-seed-2.0-mini"


class TranscribeAudioTool:
    """Transcribe local speech with an audio-capable model, independent of the main model."""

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
                        provider="volcengine-audio",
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
            name="transcribe_audio",
            description=(
                "Transcribe speech in an MP3, WAV, or M4A workspace audio file. "
                "Sends the selected file to Volcengine's audio-capable model; use this "
                "instead of inspect_file or run_command for audio attachments."
            ),
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    "total_bytes": {"type": "integer", "minimum": 1},
                    "model": {"const": _TRANSCRIPTION_MODEL},
                    "transcript": {"type": "string"},
                },
                "required": ["path", "sha256", "total_bytes", "model", "transcript"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.NETWORK_READ,
            resource_scopes=["workspace:read", "network:http:read", "secret:reference"],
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
        target = resolve_workspace_path(context.workspace, requested)
        media_type = _MEDIA_TYPES.get(target.suffix.casefold())
        if media_type is None:
            raise ValueError("Unsupported audio format; expected MP3, WAV, or M4A.")
        raw = read_bytes_bounded(target, _MAX_AUDIO_BYTES, "Audio exceeds 10 MiB limit.")
        if not raw:
            raise ValueError("Audio file is empty.")
        response: Any = self._get_client().responses.create(
            model=_TRANSCRIPTION_MODEL,
            input=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": (
                                "Transcribe the speech in this audio verbatim. "
                                "Output only the transcript."
                            ),
                        },
                        {
                            "type": "input_audio",
                            "audio_url": (
                                f"data:{media_type};base64," + base64.b64encode(raw).decode("ascii")
                            ),
                        },
                    ],
                }
            ],
            max_output_tokens=8_192,
        )
        transcript = _response_text(response)
        if not transcript:
            raise RuntimeError("Audio model returned no transcript.")
        return {
            "path": requested,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "total_bytes": len(raw),
            "model": _TRANSCRIPTION_MODEL,
            "transcript": transcript,
        }


def _response_text(response: Any) -> str:
    if str(getattr(response, "status", "")).casefold().split(".")[-1] != "completed":
        raise RuntimeError("Audio transcription did not complete.")
    pieces: list[str] = []
    for item in cast(list[Any], getattr(response, "output", [])):
        if getattr(item, "type", None) != "message":
            continue
        for part in cast(list[Any], getattr(item, "content", [])):
            if getattr(part, "type", None) == "output_text":
                pieces.append(str(getattr(part, "text", "")))
    return "\n".join(pieces).strip()
