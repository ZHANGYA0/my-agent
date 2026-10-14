"""通过真实 headless browser 渲染页面的受审批工具。"""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import urlsplit

from my_agent.domain.models import (
    RiskLevel,
    SourceReference,
    SourceReferenceKind,
    ToolSideEffect,
    ToolSpec,
)
from my_agent.tools.external_protocol import BrowserBackend
from my_agent.tools.failures import PublicToolError, ToolFailureCode, browser_error_evidence
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class BrowserRenderTool:
    def __init__(self, backend: BrowserBackend) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_render",
            description=(
                "Render one approved HTTP(S) page and return the rendered page's HTML in html "
                "without HTML-to-text conversion, filtering, or an extracted filter summary. "
                "Model context delivery may page the saved result; use tool_result_read or "
                "tool_result_search for exact markup, labels, attributes and URLs. "
                "Browser-internal error pages are failures, not source documents. A rendered "
                "HTTP(S) page can still be an access challenge; inspect its content before use."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 90},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "html": {"type": "string"},
                    "stderr": {"type": "string"},
                    "truncated": {"type": "boolean"},
                },
                "required": [
                    "url", "html", "stderr", "truncated",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.BROWSER,
            resource_scopes=["network:http:read", "workspace:browser-profile"],
            timeout_seconds=95,
            max_concurrency=2,
            max_result_bytes=262_144,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="page", message="navigating")
        )
        page = await self._backend.render(
            str(arguments["url"]),
            timeout_seconds=float(arguments.get("timeout_seconds", 45)),
            context=context,
        )
        # Chromium can finish loading its own error UI after a failed navigation.
        # Its DOM is not a successful retrieval of the requested public document.
        if urlsplit(page.url).scheme.casefold() not in {"http", "https"}:
            error = PublicToolError(ToolFailureCode.CONNECTION_FAILED)
            error.source_response = browser_error_evidence({
                "phase": "navigation_result", "requested_url": str(arguments["url"]),
                "returned_url": page.url, "html": page.html, "stderr": page.stderr,
            }, truncated=page.truncated)
            raise error
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="page", message="rendered")
        )
        if page.truncated:
            error = PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)
            error.source_response = browser_error_evidence({
                "phase": "final_snapshot", "url": page.url, "html": page.html,
                "stderr": page.stderr,
            }, truncated=True)
            raise error
        return {
            "url": page.url,
            "html": page.html,
            "stderr": page.stderr,
            "truncated": page.truncated,
        }

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        return [
            SourceReference(
                kind=SourceReferenceKind.PAGE_READ,
                url=str(payload["url"]),
            )
        ]
