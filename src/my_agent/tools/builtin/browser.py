"""通过会话浏览器渲染页面的受审批工具, 兼容独立渲染后端。"""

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
            version="2",
            description=(
                "Open an approved HTTP(S) URL, or reread an existing page_id without navigation. "
                "Return page_id for continuing this conversation's browser page, and HTML in html "
                "without HTML-to-text conversion, filtering, or an extracted filter summary. "
                "Model context delivery may page the saved result; use tool_result_read or "
                "tool_result_search for exact markup, labels, attributes and URLs. "
                "Browser-internal error pages are failures, not source documents. A rendered "
                "HTTP(S) page can still be an access challenge; inspect its content before use. "
                "If ordinary fetching returns only client-rendering scaffolding or an "
                "interstitial, rendering may recover the page. Do not bypass CAPTCHAs or "
                "access controls. When browser_handoff is available, use it with page_id "
                "for required user login/verification rather than retrying the same challenge."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "minLength": 1},
                    "page_id": {"type": "string", "format": "uuid"},
                    "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 90},
                },
                "oneOf": [{"required": ["url"]}, {"required": ["page_id"]}],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "html": {"type": "string"},
                    "stderr": {"type": "string"},
                    "truncated": {"type": "boolean"},
                    "page_id": {"type": ["string", "null"]},
                    "title": {"type": ["string", "null"]},
                    "status_code": {"type": ["integer", "null"]},
                },
                "required": [
                    "url",
                    "html",
                    "stderr",
                    "truncated",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.BROWSER,
            resource_scopes=["network:http:read", "workspace:browser-profile"],
            record_page_url_fields=["url"],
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
        extra: dict[str, Any] = {}
        if arguments.get("page_id"):
            extra["page_id"] = str(arguments["page_id"])
        page = await self._backend.render(
            str(arguments.get("url", "")),
            timeout_seconds=float(arguments.get("timeout_seconds", 45)),
            context=context,
            **extra,
        )
        # Chromium can finish loading its own error UI after a failed navigation.
        # Its DOM is not a successful retrieval of the requested public document.
        if urlsplit(page.url).scheme.casefold() not in {"http", "https"}:
            error = PublicToolError(ToolFailureCode.CONNECTION_FAILED)
            error.source_response = browser_error_evidence(
                {
                    "phase": "navigation_result",
                    "requested_url": str(arguments.get("url", "")),
                    "returned_url": page.url,
                    "html": page.html,
                    "stderr": page.stderr,
                },
                truncated=page.truncated,
            )
            raise error
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="page", message="rendered")
        )
        if page.truncated:
            error = PublicToolError(ToolFailureCode.SOURCE_RESPONSE_TRUNCATED)
            error.source_response = browser_error_evidence(
                {
                    "phase": "final_snapshot",
                    "url": page.url,
                    "html": page.html,
                    "stderr": page.stderr,
                },
                truncated=True,
            )
            raise error
        result: dict[str, Any] = {
            "url": page.url,
            "html": page.html,
            "stderr": page.stderr,
            "truncated": page.truncated,
        }
        if page.page_id is not None:
            result.update(page_id=page.page_id, title=page.title, status_code=page.status_code)
        return result

    def source_references(self, result: Any) -> list[SourceReference]:
        payload = cast(dict[str, Any], result) if isinstance(result, dict) else {}
        return [
            SourceReference(
                kind=SourceReferenceKind.PAGE_READ,
                url=str(payload["url"]),
            )
        ]
