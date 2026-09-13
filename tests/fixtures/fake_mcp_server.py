from __future__ import annotations

import json
import os
import sys
from typing import Any


def respond(message: dict[str, Any]) -> None:
    request_id = message.get("id")
    method = message.get("method")
    if request_id is None:
        return
    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fixture", "version": "1"},
        }
    elif method == "tools/list":
        meta = message.get("params", {}).get("_meta")
        if meta is not None and (
            meta.get("io.modelcontextprotocol/protocolVersion") != "2026-07-28"
            or "io.modelcontextprotocol/clientInfo" not in meta
            or "io.modelcontextprotocol/clientCapabilities" not in meta
        ):
            raise ValueError("invalid modern MCP request metadata")
        result = {
            "tools": [
                {
                    "name": "add",
                    "description": "Add two integers.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                        "required": ["a", "b"],
                    },
                }
            ]
        }
    elif method == "tools/call":
        params = message.get("params", {})
        meta = params.get("_meta")
        if meta is not None and (
            meta.get("io.modelcontextprotocol/protocolVersion") != "2026-07-28"
            or "io.modelcontextprotocol/clientInfo" not in meta
            or "io.modelcontextprotocol/clientCapabilities" not in meta
        ):
            raise ValueError("invalid modern MCP request metadata")
        arguments = params.get("arguments", {})
        if params.get("name") == "secret_status":
            token = os.environ.get("FIXTURE_SECRET", "")
            result = {
                "content": [{"type": "text", "text": "configured" if token else "missing"}],
                "structuredContent": {"configured": bool(token), "length": len(token)},
                "isError": False,
            }
            print(
                json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}),
                flush=True,
            )
            return
        total = int(arguments.get("a", 0)) + int(arguments.get("b", 0))
        result = {
            "content": [{"type": "text", "text": str(total)}],
            "structuredContent": {"total": total},
            "isError": False,
        }
    else:
        print(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": "method not found"},
                }
            ),
            flush=True,
        )
        return
    print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)


for line in sys.stdin:
    parsed = json.loads(line)
    if isinstance(parsed, dict):
        respond(parsed)
