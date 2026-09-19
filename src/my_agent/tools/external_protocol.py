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


class BrowserBackend(Protocol):
    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage: ...


class BrowserInteractionStep(BaseModel):
    action: Literal["fill", "click", "submit", "wait", "download"]
    selector: str | None = Field(default=None, min_length=1, max_length=500)
    value: str | None = Field(default=None, max_length=4_000)
    wait_ms: int = Field(default=500, ge=0, le=10_000)
    destination: str | None = Field(default=None, min_length=1, max_length=500)
    sensitive_value: bool = False


class BrowserInteractionResult(BaseModel):
    url: str
    title: str
    html: str
    truncated: bool = False
    path: str | None = None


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
