"""在 Sandbox 中通过 JSON-RPC stdio 调用一台已配置 MCP server。"""

from __future__ import annotations

import json
from typing import Any, cast

from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.external_protocol import McpServerDefinition
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.secrets import DenyAllSecretResolver, SecretResolver


class StdioMcpClient:
    def __init__(self, sandbox: SandboxBackend, secrets: SecretResolver | None = None) -> None:
        self._sandbox = sandbox
        self._secrets = secrets or DenyAllSecretResolver()

    async def request(
        self,
        server: McpServerDefinition,
        *,
        method: str,
        params: dict[str, Any],
        context: ToolExecutionContext,
    ) -> dict[str, Any]:
        client_info = {"name": "my-agent", "version": "0.2"}
        if server.protocol_version >= "2026-07-28":
            request_id = 1
            messages = [
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": {
                        **params,
                        "_meta": {
                            "io.modelcontextprotocol/clientInfo": client_info,
                            "io.modelcontextprotocol/clientCapabilities": {},
                            "io.modelcontextprotocol/protocolVersion": (server.protocol_version),
                        },
                    },
                }
            ]
        else:
            request_id = 2
            messages = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": server.protocol_version,
                        "capabilities": {},
                        "clientInfo": client_info,
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            ]
        stdin = "".join(json.dumps(message, separators=(",", ":")) + "\n" for message in messages)
        environment = {
            name: (
                self._secrets.resolve(reference, tool_name=f"mcp:{server.name}")
                if reference.startswith("secret://")
                else reference
            )
            for name, reference in server.environment.items()
        }
        result = await self._sandbox.execute(
            CommandRequest(
                executable=server.executable,
                arguments=server.arguments,
                cwd=context.workspace / server.cwd,
                stdin=stdin,
                environment=environment,
                workspace_access=server.workspace_access,
                timeout_seconds=server.timeout_seconds,
            )
        )
        if result.timed_out:
            raise TimeoutError(f"MCP server {server.name!r} exceeded its timeout.")
        if result.exit_code != 0:
            raise RuntimeError(f"MCP server {server.name!r} exited with code {result.exit_code}.")
        responses: list[dict[str, Any]] = []
        for line in result.stdout.splitlines():
            try:
                parsed: Any = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                responses.append(cast(dict[str, Any], parsed))
        response = next((item for item in responses if item.get("id") == request_id), None)
        if response is None:
            raise RuntimeError("MCP server did not return the requested JSON-RPC response.")
        if "error" in response:
            error = response["error"]
            raise RuntimeError(f"MCP request failed: {error!r}")
        raw_result = response.get("result")
        if not isinstance(raw_result, dict):
            raise RuntimeError("MCP response result must be an object.")
        return cast(dict[str, Any], raw_result)
