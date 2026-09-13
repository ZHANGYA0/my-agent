"""读取同一 Run 已外置大型工具结果的有界工具。"""

from __future__ import annotations

from typing import Any

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.results import ToolResultStore


class ReadToolResultTool:
    def __init__(self, store: ToolResultStore) -> None:
        self._store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="tool_result_read",
            description=("Read a byte range from a previously truncated tool result in this run."),
            input_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "pattern": "^tool-result://"},
                    "offset_bytes": {"type": "integer", "minimum": 0},
                    "limit_bytes": {"type": "integer", "minimum": 1, "maximum": 65536},
                },
                "required": ["ref"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "offset_bytes": {"type": "integer"},
                    "returned_bytes": {"type": "integer"},
                    "total_bytes": {"type": "integer"},
                    "has_more": {"type": "boolean"},
                    "content": {"type": "string"},
                },
                "required": [
                    "ref",
                    "offset_bytes",
                    "returned_bytes",
                    "total_bytes",
                    "has_more",
                    "content",
                ],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["tool-result:read-own-run"],
            max_concurrency=4,
            max_result_bytes=131_072,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        result = await self._store.read_text(
            str(arguments["ref"]),
            run_id=context.run_id,
            offset_bytes=int(arguments.get("offset_bytes", 0)),
            limit_bytes=int(arguments.get("limit_bytes", 32_768)),
        )
        return result.model_dump(mode="json")
