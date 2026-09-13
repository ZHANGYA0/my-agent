"""项目自有的 Agent Telemetry 语义名称.

名称独立于 OpenTelemetry SDK, 使 Runtime 只依赖项目自己的稳定语义。
"""

RUN_SPAN = "agent.run"
MODEL_SPAN = "agent.model.generate"
TOOL_SPAN = "agent.tool.execute"
STEERING_SPAN = "agent.steering.request"

RUN_ID = "agent.run.id"
CONVERSATION_ID = "agent.conversation.id"
TURN_ID = "agent.turn.id"
MODEL_CALL_ID = "agent.model.call.id"
TOOL_CALL_ID = "agent.tool.call.id"
APPROVAL_ID = "agent.approval.id"
STEERING_REQUEST_ID = "agent.steering.request.id"
STEERING_APPLIED_COUNT = "agent.steering.applied_count"
OPERATION = "agent.operation"
RUN_STATUS = "agent.run.status"
EVENT_SCHEMA_VERSION = "agent.event.schema_version"
PROVIDER_NAME = "gen_ai.provider.name"
MODEL_NAME = "gen_ai.request.model"
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
TOOL_NAME = "agent.tool.name"
TOOL_RECOVERY = "agent.tool.recovery"
ERROR_TYPE = "error.type"
