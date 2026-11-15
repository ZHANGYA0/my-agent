"""Web、浏览器和 MCP 的项目自有端口; 不暴露第三方 SDK 类型。"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from my_agent.tools.protocol import ToolExecutionContext


class WebFetchResult(BaseModel):
    url: str
    status_code: int
    content_type: str
    body: str
    truncated: bool = False
    response_date: str | None = None
    last_modified: str | None = None
    etag: str | None = None


class WebClient(Protocol):
    async def fetch(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_bytes: int,
        headers: dict[str, str] | None = None,
    ) -> WebFetchResult: ...


class WebDownloadResult(BaseModel):
    url: str
    status_code: int
    content_type: str
    content: bytes
    truncated: bool = False
    response_date: str | None = None
    last_modified: str | None = None
    etag: str | None = None


class WebDownloader(Protocol):
    async def download(
        self,
        url: str,
        *,
        timeout_seconds: float,
        max_bytes: int,
    ) -> WebDownloadResult: ...


class WebSearchHit(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    url: str = Field(min_length=1, max_length=4_096)
    snippet: str = Field(default="", max_length=4_000)


class WebSearchResult(BaseModel):
    query: str
    results: list[WebSearchHit]


class WebArchiveHit(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    original_url: str = Field(min_length=1, max_length=4_096)
    archive_url: str = Field(min_length=1, max_length=4_096)
    text_url: str | None = Field(default=None, max_length=4_096)
    captured_at: str = Field(pattern=r"^\d{14}$")
    archived_http_status: int | None = Field(default=None, ge=100, le=599)
    snippet: str = Field(default="", max_length=4_000)


class WebArchiveSearchResult(BaseModel):
    query: str
    results: list[WebArchiveHit]
    next_offset: int | None = None
    estimated_total: int | None = None


class WebSearchClient(Protocol):
    async def search(
        self,
        query: str,
        *,
        max_results: int,
        language: str | None,
        timeout_seconds: float,
    ) -> WebSearchResult: ...


class BrowserPage(BaseModel):
    url: str
    html: str
    stderr: str = ""
    truncated: bool = False
    page_id: str | None = None
    title: str | None = None
    status_code: int | None = None


class BrowserBackend(Protocol):
    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage: ...


class BrowserInteractionStep(BaseModel):
    action: Literal["fill", "click", "submit", "wait", "download", "seek", "screenshot"]
    selector: str | None = Field(default=None, min_length=1, max_length=500)
    value: str | None = Field(default=None, max_length=4_000)
    wait_ms: int = Field(default=500, ge=0, le=10_000)
    destination: str | None = Field(default=None, min_length=1, max_length=500)
    time_seconds: float | None = Field(default=None, ge=0, le=86_400)
    sensitive_value: bool = False


class MediaSeekObservation(BaseModel):
    selector: str
    requested_seconds: float
    actual_seconds: float
    duration_seconds: float | None = None
    ready_state: int
    frame_time_seconds: float | None = None
    frame_end_seconds: float | None = None
    verification: Literal["unverified", "frame_interval"] = "unverified"
    screenshot_verified: bool = False


class BrowserInteractionResult(BaseModel):
    url: str
    title: str
    html: str
    truncated: bool = False
    path: str | None = None
    page_id: str | None = None
    status_code: int | None = None
    capture_verification: Literal[
        "not_requested",
        "page_screenshot_unverified",
        "media_frame_verified",
    ] = "not_requested"
    media_observations: list[MediaSeekObservation] = Field(
        default_factory=list[MediaSeekObservation]
    )


class BrowserInteractionBackend(Protocol):
    async def interact(
        self,
        url: str,
        steps: list[BrowserInteractionStep],
        *,
        timeout_seconds: float,
        max_bytes: int,
        context: ToolExecutionContext,
    ) -> BrowserInteractionResult: ...


class McpServerDefinition(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    executable: str = Field(min_length=1)
    arguments: list[str] = Field(default_factory=list[str])
    cwd: str = "."
    timeout_seconds: float = Field(default=30, gt=0, le=120)
    protocol_version: str = Field(default="2026-07-28", min_length=10, max_length=20)
    environment: dict[str, str] = Field(default_factory=dict[str, str])
    workspace_access: Literal["read", "write"] = "read"


class McpClient(Protocol):
    async def request(
        self,
        server: McpServerDefinition,
        *,
        method: str,
        params: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]: ...
