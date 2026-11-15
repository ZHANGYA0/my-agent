"""Shared browser backend; legacy media worker remains the action implementation."""

from __future__ import annotations

from my_agent.tools.adapters.browser_sessions import BrowserSessions
from my_agent.tools.adapters.chromium_interaction import SandboxedChromiumInteraction
from my_agent.tools.external_protocol import (
    BrowserInteractionResult,
    BrowserInteractionStep,
    BrowserPage,
)
from my_agent.tools.failures import PublicToolError, ToolFailureCode, browser_error_evidence
from my_agent.tools.protocol import ToolExecutionContext


class SessionBrowser:
    def __init__(self, sessions: BrowserSessions, worker: SandboxedChromiumInteraction) -> None:
        self.sessions = sessions
        self.worker = worker

    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
        page_id: str | None = None,
    ) -> BrowserInteractionResult:
        # A continued page has no initialization URL, so cannot trigger fresh-player
        # recovery. Initial media URLs retain the existing pure-media-only recovery.
        async with self.sessions.lease(context, url=url or None, page_id=page_id) as lease:
            try:
                result = await self.worker.interact(
                    url,
                    steps,
                    timeout_seconds=timeout_seconds,
                    max_bytes=max_bytes,
                    context=context,
                    session=lease,
                )
            except PublicToolError as error:
                original = error.source_response
                error.source_response = browser_error_evidence(
                    {
                        "page_id": lease["page_id"],
                        "guidance": "The page is retained. Earlier actions may have completed. "
                        "Reread this page_id before deciding what to do; do not replay steps.",
                        "original_failure": (
                            original.model_dump(mode="json") if original else None
                        ),
                    },
                    truncated=bool(original and original.truncated),
                )
                raise
            if not result.url.startswith(("http://", "https://")):
                error = PublicToolError(ToolFailureCode.CONNECTION_FAILED)
                error.source_response = browser_error_evidence(
                    {
                        "requested_url": url,
                        "returned_url": result.url,
                        "html": result.html,
                        "page_id": lease["page_id"],
                    }
                )
                raise error
            await self.sessions.validate_url(result.url)
            return result.model_copy(update={"page_id": lease["page_id"]})

    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
        page_id: str | None = None,
    ) -> BrowserPage:
        result = await self.interact(
            url,
            [],
            timeout_seconds=timeout_seconds,
            max_bytes=64 * 1024 * 1024,
            context=context,
            page_id=page_id,
        )
        return BrowserPage(
            url=result.url,
            html=result.html,
            title=result.title,
            status_code=result.status_code,
            page_id=result.page_id,
        )
