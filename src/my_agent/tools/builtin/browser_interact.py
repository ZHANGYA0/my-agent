"""受审批的有界浏览器交互工具。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.external_protocol import (
    BrowserInteractionBackend,
    BrowserInteractionStep,
)
from my_agent.tools.failures import PublicToolError, ToolFailureCode, browser_error_evidence
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress
from my_agent.tools.secrets import DenyAllSecretResolver, SecretResolver

_FORBIDDEN_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "payment",
    "checkout",
    "credit-card",
    "card-number",
    "cardnumber",
    "cvv",
    "cvc",
)


class BrowserInteractTool:
    def __init__(
        self,
        backend: BrowserInteractionBackend,
        secrets: SecretResolver | None = None,
    ) -> None:
        self._backend = backend
        self._secrets = secrets or DenyAllSecretResolver()

    @property
    def spec(self) -> ToolSpec:
        step_schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["fill", "click", "submit", "wait", "download", "seek", "screenshot"],
                },
                "selector": {"type": "string", "minLength": 1, "maxLength": 500},
                "value": {"type": "string", "maxLength": 4_000},
                "wait_ms": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10_000,
                    "description": (
                        "Wait duration or post-action delay in milliseconds, not seconds."
                    ),
                },
                "destination": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 500,
                    "description": "Workspace output path; only for download or screenshot.",
                },
                "time_seconds": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 86_400,
                    "description": (
                        "Exact media timestamp in seconds (30 means 30.000), only for seek. "
                        "Selects the frame covering this instant, not a nearby frame."
                    ),
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        }
        return ToolSpec(
            name="browser_interact",
            version="3",
            description=(
                "Execute one explicitly approved sequence of fill, click, submit, wait, "
                "download, media seek, or viewport screenshot steps in a conversation-owned "
                "browser. Use url to open a new page, or page_id to continue the existing "
                "page without reloading. The browser session is shared with browser_render. "
                "A seek step targets an HTML media element such as video and a "
                "screenshot writes a PNG that can be inspected with image tools. Seek "
                "returns requested/actual media time and the verified half-open frame "
                "interval [frame_time_seconds, frame_end_seconds). Frame start may precede "
                "the target legitimately. Boundary recovery may position playback inside "
                "that SAME verified frame; actual_seconds reports the real clock and does "
                "not replace requested_seconds. Both must lie inside the reported interval. "
                "screenshot_verified means capture passed frame/time and conservative "
                "viewport visibility checks, not a pixel-identity proof. A poster, hidden "
                "video, or substantial overlay can fail with MEDIA_FRAME_OBSCURED; reveal "
                "the video using normal player controls and re-seek before capture. "
                "Player labels show whole seconds, not necessarily an exact instant. A failed seek "
                "does not produce a timestamp-verified screenshot. Payment and "
                "CAPTCHA actions are unsupported. Each call may contain at most one output "
                "step (download or screenshot); combine seek and one screenshot in a call."
                " A wait step uses wait_ms in milliseconds (for example, 3000 for three "
                "seconds); time_seconds is only the target media timestamp for seek. "
                "Seek performs bounded loading recovery internally; callers need not "
                "construct start-time URLs or guess initialization delays. Fresh-player "
                "recovery is restricted to pure wait/seek/screenshot sequences and known "
                "player capabilities, never replaying submissions or downloads. "
                "Without seek, capture_verification is page_screenshot_unverified, even "
                "if the URL contains a timestamp; this is not exact-time video evidence."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1, "maxLength": 4_096},
                    "page_id": {"type": "string", "format": "uuid"},
                    "steps": {
                        "type": "array",
                        "items": step_schema,
                        "minItems": 1,
                        "maxItems": 20,
                    },
                    "timeout_seconds": {"type": "number", "minimum": 5, "maximum": 120},
                    "max_bytes": {
                        "type": "integer",
                        "minimum": 1_024,
                        "maximum": 64 * 1024 * 1024,
                    },
                },
                "required": ["steps"],
                "oneOf": [{"required": ["url"]}, {"required": ["page_id"]}],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "title": {"type": "string"},
                    "html": {"type": "string"},
                    "truncated": {"type": "boolean"},
                    "path": {"type": ["string", "null"]},
                    "page_id": {"type": ["string", "null"]},
                    "status_code": {"type": ["integer", "null"]},
                    "capture_verification": {
                        "type": "string",
                        "enum": [
                            "not_requested",
                            "page_screenshot_unverified",
                            "media_frame_verified",
                        ],
                    },
                    "media_observations": {
                        "type": "array",
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "selector": {"type": "string"},
                                "requested_seconds": {"type": "number"},
                                "actual_seconds": {"type": "number"},
                                "duration_seconds": {"type": ["number", "null"]},
                                "ready_state": {"type": "integer"},
                                "frame_time_seconds": {"type": ["number", "null"]},
                                "frame_end_seconds": {"type": ["number", "null"]},
                                "verification": {
                                    "type": "string",
                                    "enum": ["unverified", "frame_interval"],
                                },
                                "screenshot_verified": {"type": "boolean"},
                            },
                            "required": [
                                "selector",
                                "requested_seconds",
                                "actual_seconds",
                                "duration_seconds",
                                "ready_state",
                                "frame_time_seconds",
                                "frame_end_seconds",
                                "verification",
                                "screenshot_verified",
                            ],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["url", "title", "html", "truncated", "path", "media_observations"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.BROWSER,
            resource_scopes=[
                "network:http:read",
                "browser:interact",
                "workspace:browser-profile",
                "workspace:write",
                "secret:reference",
            ],
            record_page_url_fields=["url"],
            timeout_seconds=125,
            max_concurrency=1,
            max_result_bytes=300_000,
        )

    def validate_arguments(self, arguments: dict[str, Any]) -> None:
        """Check action-specific requirements without running a browser or policy."""
        self._validate_action_fields(cast(list[dict[str, Any]], arguments["steps"]))

    @staticmethod
    def _validate_action_fields(steps: list[dict[str, Any]]) -> None:
        for index, step in enumerate(steps):
            action = str(step["action"])
            allowed = {"action", "wait_ms"}
            if action in {"fill", "click", "submit", "download", "seek"}:
                allowed.add("selector")
                if not step.get("selector"):
                    raise ValueError(f"steps[{index}] {action} requires selector.")
            if action == "fill":
                allowed.add("value")
                if step.get("value") is None:
                    raise ValueError(f"steps[{index}] fill requires value.")
            if action in {"download", "screenshot"}:
                allowed.add("destination")
                if not step.get("destination"):
                    raise ValueError(f"steps[{index}] {action} requires destination.")
            if action == "seek":
                allowed.add("time_seconds")
                if step.get("time_seconds") is None:
                    raise ValueError(f"steps[{index}] seek requires time_seconds.")
            unexpected = set(step) - allowed
            if unexpected:
                hint = (
                    "Wait uses wait_ms in milliseconds; time_seconds is only for seek."
                    if action == "wait" and "time_seconds" in unexpected
                    else "Remove fields that do not apply to this action."
                )
                raise ValueError(
                    f"steps[{index}] {action} does not accept {sorted(unexpected)}. {hint}"
                )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        url = str(arguments.get("url", ""))
        raw_steps = cast(list[dict[str, Any]], arguments["steps"])
        self.validate_arguments(arguments)
        self._validate_steps(url, raw_steps)
        resolved_steps: list[BrowserInteractionStep] = []
        for raw in raw_steps:
            value = raw.get("value")
            sensitive_value = False
            if isinstance(value, str) and value.startswith("secret://"):
                if not url:
                    raise ValueError(
                        "Secret fill requires an explicit target URL; do not infer its scope."
                    )
                value = self._secrets.resolve(
                    value,
                    tool_name="browser_interact",
                    target_url=url,
                )
                sensitive_value = True
            resolved_steps.append(
                BrowserInteractionStep.model_validate(
                    {**raw, "value": value, "sensitive_value": sensitive_value}
                )
            )
        await context.report_progress(
            ToolProgress(completed=0, total=len(resolved_steps), unit="browser_step")
        )
        extra: dict[str, Any] = {}
        if arguments.get("page_id"):
            extra["page_id"] = str(arguments["page_id"])
        result = await self._backend.interact(
            url,
            resolved_steps,
            timeout_seconds=float(arguments.get("timeout_seconds", 90)),
            max_bytes=int(arguments.get("max_bytes", 64 * 1024 * 1024)),
            context=context,
            **extra,
        )
        if result.truncated:
            error = PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)
            error.source_response = browser_error_evidence(
                {
                    "phase": "final_snapshot",
                    "url": result.url,
                    "path": result.path,
                    "media_observations": [
                        item.model_dump(mode="json") for item in result.media_observations
                    ],
                    "guidance": "Earlier browser actions may have completed; inspect output "
                    "paths before retrying. Incomplete HTML is not a full source read.",
                },
                truncated=True,
            )
            raise error
        await context.report_progress(
            ToolProgress(
                completed=len(resolved_steps),
                total=len(resolved_steps),
                unit="browser_step",
            )
        )
        return result.model_dump(mode="json")

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        return [SourceReference(kind=SourceReferenceKind.PAGE_READ, url=str(payload["url"]))]

    @staticmethod
    def _validate_steps(url: str, steps: list[dict[str, Any]]) -> None:
        searchable = " ".join(
            [url]
            + [
                " ".join(str(step.get(field, "")) for field in ("selector", "destination"))
                for step in steps
            ]
        ).casefold()
        if any(marker in searchable for marker in _FORBIDDEN_MARKERS):
            raise PermissionError("Payment and CAPTCHA browser interactions are not supported.")
        outputs = [step for step in steps if step.get("action") in {"download", "screenshot"}]
        if len(outputs) > 1:
            raise ValueError("Only one browser download or screenshot is allowed per action.")
        for step in steps:
            action = step.get("action")
            selector = step.get("selector")
            if action in {"fill", "click", "submit", "download", "seek"} and not selector:
                raise ValueError(f"Browser step {action!r} requires a selector.")
            if action == "fill" and step.get("value") is None:
                raise ValueError("Browser fill steps require a value or secret reference.")
            if action == "download" and not step.get("destination"):
                raise ValueError("Browser download steps require a destination.")
            if action == "seek" and step.get("time_seconds") is None:
                raise ValueError("Browser seek steps require time_seconds.")
            if action == "screenshot":
                destination = step.get("destination")
                if not destination:
                    raise ValueError("Browser screenshot steps require a destination.")
                if Path(str(destination)).suffix.casefold() != ".png":
                    raise ValueError("Browser screenshots must use a .png destination.")
