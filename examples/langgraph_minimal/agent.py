"""学习示例：模型选择 add 工具，LangGraph 执行工具并继续调用模型。"""

# ruff: noqa: RUF001, RUF002, RUF003

import os
import sys

from langchain_core.messages import SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition


# 1. 工具的实际功能由我们编写；@tool 根据函数签名生成工具描述。
@tool
def add(a: int, b: int) -> int:
    """计算两个整数的和。"""
    return a + b


def build_agent():
    api_key = os.getenv("MY_AGENT_DEEPSEEK_API_KEY") or os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise SystemExit("请先设置 MY_AGENT_DEEPSEEK_API_KEY 或 DEEPSEEK_API_KEY。")

    # 2. 模型接入：使用 DeepSeek 的 OpenAI 兼容接口。
    model = ChatOpenAI(
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
        api_key=api_key,
        extra_body={"thinking": {"type": "disabled"}},
        temperature=0,
        max_tokens=512,
        timeout=30,
        max_retries=0,
    ).bind_tools([add])

    # 3. 模型节点只返回新消息；MessagesState 会将它追加到已有消息中。
    def call_model(state: MessagesState):
        reply = model.invoke(
            [
                SystemMessage(content="遇到加法必须调用 add 工具，不要心算。用中文简短回答。"),
                *state["messages"],
            ]
        )
        return {"messages": [reply]}

    # 4. 图里只有两个节点：调用模型，以及执行模型选中的工具。
    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode([add]))
    graph.add_edge(START, "model")
    # 有 tool_calls → tools；没有 tool_calls → END。这个判断由 tools_condition 提供。
    graph.add_conditional_edges("model", tools_condition)
    graph.add_edge("tools", "model")
    return graph.compile()


if __name__ == "__main__":
    agent = build_agent()
    question = " ".join(sys.argv[1:]) or "请用工具计算 37 + 58。"
    print(f"用户：{question}")

    # 5. 打印节点完成后的消息，直观看到 model → tools → model。
    # 这是节点进度流，不是逐 Token 输出；recursion_limit 限制最多执行的图步数。
    for update in agent.stream(
        {"messages": [("user", question)]},
        config={"recursion_limit": 6},
        stream_mode="updates",
    ):
        for node_name, changes in update.items():
            print(f"\n[节点：{node_name}]")
            for message in changes["messages"]:
                message.pretty_print()
