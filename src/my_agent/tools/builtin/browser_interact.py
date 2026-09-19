"""受审批的有界浏览器交互工具。"""

from __future__ import annotations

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
                "action": {"enum": ["fill", "click", "submit", "wait", "download"]},
                "selector": {"type": "string", "minLength": 1, "maxLength": 500},
                "value": {"type": "string", "maxLength": 4_000},
                "wait_ms": {"type": "integer", "minimum": 0, "maximum": 10_000},
                "destination": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            "required": ["action"],
            "additionalProperties": False,
        }
        return ToolSpec(
            name="browser_interact",
            description=(
                "Execute one explicitly approved sequence of fill, click, submit, wait, or "
                "download steps in a temporary headless browser. Payment and CAPTCHA actions "
                "are unsupported."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1, "maxLength": 4_096},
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
                        "maximum": 250_000,
                    },
                },
                "required": ["url", "steps"],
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
                },
                "required": ["url", "title", "html", "truncated", "path"],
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
            timeout_seconds=125,
            max_concurrency=1,
            max_result_bytes=300_000,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        url = str(arguments["url"])
        raw_steps = cast(list[dict[str, Any]], arguments["steps"])
        self._validate_steps(url, raw_steps)
        resolved_steps: list[BrowserInteractionStep] = []
        for raw in raw_steps:
            value = raw.get("value")
            sensitive_value = False
            if isinstance(value, str) and value.startswith("secret://"):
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
        result = await self._backend.interact(
            url,
            resolved_steps,
            timeout_seconds=float(arguments.get("timeout_seconds", 90)),
            max_bytes=int(arguments.get("max_bytes", 200_000)),
            context=context,
        )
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
        downloads = [step for step in steps if step.get("action") == "download"]
        if len(downloads) > 1:
            raise ValueError("Only one browser download is allowed per approved action.")
        for step in steps:
            action = step.get("action")
            selector = step.get("selector")
            if action in {"fill", "click", "submit", "download"} and not selector:
                raise ValueError(f"Browser step {action!r} requires a selector.")
            if action == "fill" and step.get("value") is None:
                raise ValueError("Browser fill steps require a value or secret reference.")
            if action == "download" and not step.get("destination"):
                raise ValueError("Browser download steps require a destination.")
