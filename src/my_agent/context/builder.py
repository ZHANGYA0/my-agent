"""默认上下文组装器."""

from __future__ import annotations

from my_agent.domain.models import ModelRequest, RunState, ToolSpec


class DefaultContextBuilder:
    """把 reducer 已投影的归一化历史交给 Provider."""

    def __init__(self, *, max_output_tokens: int | None = None) -> None:
        self._max_output_tokens = max_output_tokens

    def build(self, state: RunState, tools: list[ToolSpec]) -> ModelRequest:
        """复制历史和工具说明, 避免 Provider 修改 RunState 内部列表."""

        return ModelRequest(
            model=state.model,
            instructions=state.instructions,
            items=list(state.items),
            tools=tools,
            max_output_tokens=self._max_output_tokens,
        )
