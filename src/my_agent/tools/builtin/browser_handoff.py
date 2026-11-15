"""Explicit human takeover, separate from permission approval."""

from __future__ import annotations

from typing import Any

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.tools.adapters.session_browser import SessionBrowser
from my_agent.tools.protocol import ToolExecutionContext


class BrowserHandoffTool:
    def __init__(self, browser: SessionBrowser) -> None:
        self.browser = browser

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_handoff",
            version="1",
            description="Ask the user to complete login or website verification in this "
            "conversation's existing browser page. Keeps the page and pauses the "
            "agent until the user continues or cancels. Not a permission grant.",
            input_schema={
                "type": "object",
                "properties": {
                    "page_id": {"type": "string", "format": "uuid"},
                    "reason": {"type": "string", "minLength": 1, "maxLength": 1000},
                },
                "required": ["page_id", "reason"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.BROWSER,
            resource_scopes=["browser:interact", "workspace:browser-profile"],
            max_concurrency=1,
            timeout_seconds=25,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        result = await self.browser.sessions.handoff(context, str(arguments["page_id"]))
        return {**result, "reason": str(arguments["reason"])}

    def human_input_request(self, result: Any) -> dict[str, Any]:
        return {"page_id": result["page_id"], "reason": result["reason"]}

    async def resume_human(
        self, request: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        page_id = str(request["page_id"])
        await self.browser.sessions.release_handoff(context, page_id)
        # Reading is deliberately the first operation. Never navigate or replay steps.
        result = await self.browser.render("", page_id=page_id, timeout_seconds=30, context=context)
        return result.model_dump(mode="json")
