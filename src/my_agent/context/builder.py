"""把领域层 RunState 转换成模型无关的 ModelRequest。

调用位置位于 ``AgentLoop._continue_unobserved``: Runtime 先选好“历史会话消息 + 当前 Run
消息”, 本类再复制这些数据、附加工具契约并处理外部不可信内容。厂商专用的消息格式转换
仍由具体 Provider adapter 完成。
"""

from __future__ import annotations

from my_agent.context.media import image_references
from my_agent.context.protocol import TokenEstimator
from my_agent.context.tool_data_boundary import TOOL_DATA_SYSTEM_RULE, wrap_tool_data
from my_agent.context.tool_delivery import project_tool_result
from my_agent.domain.models import ModelRequest, RunState, ToolSpec


class DefaultContextBuilder:
    """把 reducer 已投影的归一化历史安全地交给 Provider。

    ContextBuilder 不负责决定保留多少历史, 也不调用模型压缩; 这两个决策在 Runtime 中完成。
    它在进入模型前统一限制工具结果的交付大小, 保留事件中的完整输出与恢复引用。
    发出的 ModelRequest 不共享 RunState 内部可变对象, 并给外部数据增加不可信边界。
    """

    def __init__(self, *, max_output_tokens: int | None = None,
                 token_estimator: TokenEstimator | None = None) -> None:
        self._max_output_tokens = max_output_tokens
        self._token_estimator = token_estimator

    def build(self, state: RunState, tools: list[ToolSpec]) -> ModelRequest:
        """复制历史和工具说明, 避免 Provider 修改 RunState 内部列表。

        对 ``untrusted_external`` 项统一添加具体的数据边界说明, 同时在系统指令中声明
        操作仍由用户任务、权限和审批决定。正常操作建议可以参考, 但不能自行授予权限。
        这些说明不能代替权限系统。来源标记来自框架, 不从结果正文中的自我声明推断。
        """

        # 每个 item 都创建副本。Provider adapter 可以自由转换或规范化请求, 而不会反向污染
        # reducer 得到的状态; 不可信外部结果额外包上一段显式数据边界。
        specs = {tool.name: tool for tool in tools}
        delivered = [project_tool_result(item, state.run_id, specs.get(item.name or ""),
                                         self._token_estimator) for item in state.items]
        items = [
            (
                item.model_copy(
                    update={
                        "content": wrap_tool_data(item.content or "")
                    }
                )
                if item.context_trust == "untrusted_external" and not image_references(item)
                else item.model_copy(deep=True)
            )
            for item in delivered
        ]
        # Images belong to their messages. Runtime applies the same budgeted,
        # reversible cleanup to image and text tool results; no rolling image window.
        instructions = state.instructions
        if any(item.context_trust == "untrusted_external" for item in state.items):
            # 只要上下文中存在一个外部不可信项, 就给整次模型调用增加全局约束。这里不改变
            # 原始 state.instructions, 所以后续审计仍可看到调用方最初提供的指令。
            if TOOL_DATA_SYSTEM_RULE not in instructions:
                instructions = f"{instructions}\n\n{TOOL_DATA_SYSTEM_RULE}"

        if any(
            item.kind == "tool_result"
            and item.name == "analyze_image"
            and not item.is_error
            for item in state.items
        ):
            instructions = (
                f"{instructions}\n\nIndependent image observations are available. Before "
                "passing spatial facts to a deterministic solver, make an explicit list "
                "of every observed entity and generate any compact notation by program, "
                "not by hand. Round-trip the generated representation and verify every "
                "entity, coordinate, attribute, and total count against that list. Once a "
                "deterministic solver returns a valid result for the verified input, stop "
                "seeking equivalent tools and answer. If observations materially conflict, "
                "state the unresolved uncertainty instead of inventing details."
            )

        return ModelRequest(
            model=state.model,
            instructions=instructions,
            items=items,
            tools=tools,
            tool_choice="auto",
            max_output_tokens=self._max_output_tokens,
        )
