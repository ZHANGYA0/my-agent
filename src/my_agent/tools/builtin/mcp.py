"""只连接组合根中明确配置 server 的 MCP Client 工具。"""

from __future__ import annotations

from typing import Any

from my_agent.domain.models import RiskLevel, ToolSideEffect, ToolSpec
from my_agent.tools.external_protocol import McpClient, McpServerDefinition
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class _McpToolBase:
    def __init__(self, client: McpClient, servers: list[McpServerDefinition]) -> None:
        self._client = client
        self._servers = {server.name: server for server in servers}
        if len(self._servers) != len(servers):
            raise ValueError("MCP server names must be unique.")

    def _server(self, name: str) -> McpServerDefinition:
        try:
            return self._servers[name]
        except KeyError as error:
            raise ValueError(f"MCP server {name!r} is not configured.") from error

    @property
    def _server_schema(self) -> dict[str, Any]:
        return {"type": "string", "enum": sorted(self._servers)}

    async def _request(
        self,
        server_name: str,
        method: str,
        params: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        await context.report_progress(
            ToolProgress(completed=0, total=1, unit="request", message="connecting")
        )
        result = await self._client.request(
            self._server(server_name),
            method=method,
            params=params,
            context=context,
        )
        await context.report_progress(
            ToolProgress(completed=1, total=1, unit="request", message="completed")
        )
        return result


class McpListToolsTool(_McpToolBase):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="mcp_list_tools",
            description="List tools from one explicitly configured MCP server.",
            input_schema={
                "type": "object",
                "properties": {"server": self._server_schema},
                "required": ["server"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.MCP,
            resource_scopes=["mcp:configured-server", "process:execute"],
            timeout_seconds=125,
            max_concurrency=2,
            max_result_bytes=262_144,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await self._request(str(arguments["server"]), "tools/list", {}, context)


class McpCallTool(_McpToolBase):
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="mcp_call",
            description="Call a named tool on one explicitly configured MCP server.",
            input_schema={
                "type": "object",
                "properties": {
                    "server": self._server_schema,
                    "tool": {"type": "string", "minLength": 1},
                    "arguments": {"type": "object"},
                },
                "required": ["server", "tool"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.R2_EXTERNAL_OR_COMMAND,
            has_side_effects=True,
            side_effect_type=ToolSideEffect.MCP,
            resource_scopes=["mcp:configured-server", "process:execute"],
            timeout_seconds=125,
            max_concurrency=2,
            max_result_bytes=262_144,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        return await self._request(
            str(arguments["server"]),
            "tools/call",
            {
                "name": str(arguments["tool"]),
                "arguments": arguments.get("arguments", {}),
            },
            context,
        )
