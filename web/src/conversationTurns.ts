import type { AgentEvent, ConversationProjection } from "./protocol";
import { numberValue, stringValue } from "./protocol";

export interface UsageDetail {
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
  costUsd: number | null;
}

export interface ToolCallDetail {
  callId: string;
  name: string;
  arguments: Record<string, unknown> | null;
}

export interface ToolStepDetail {
  callId: string;
  name: string;
  arguments: Record<string, unknown> | null;
  output: string | null;
  isError: boolean;
  status: "running" | "completed" | "failed";
  at: string;
}

export interface ToolTurnSummary {
  name: string;
  status: "running" | "completed" | "failed";
  outputPreview: string | null;
}

export type TranscriptStep =
  | { kind: "user"; content: string; at: string }
  | {
      kind: "assistant";
      provider: string | null;
      model: string | null;
      text: string | null;
      toolCalls: ToolCallDetail[];
      usage: UsageDetail | null;
      at: string;
    }
  | { kind: "tool"; step: ToolStepDetail };

export interface SessionOverview {
  conversationId: string;
  workspacePath: string;
  workspaceRoot: string;
  startedAt: string;
  endedAt: string | null;
  runCount: number;
  messageCount: number;
  totalInputTokens: number;
  totalOutputTokens: number;
  totalTokens: number;
  totalCostUsd: number;
  latestStatus: string;
  model: string | null;
}

export interface ConversationTurn {
  index: number;
  runId: string;
  status: string;
  startedAt: string;
  endedAt: string | null;
  durationMs: number | null;
  input: string;
  output: string;
  model: string | null;
  provider: string | null;
  workspacePath: string;
  inputTokens: number | null;
  outputTokens: number | null;
  totalTokens: number | null;
  costUsd: number | null;
  tools: ToolTurnSummary[];
  toolDetails: ToolStepDetail[];
  steps: TranscriptStep[];
  error: string | null;
  pausedReason: string | null;
}

export function buildSessionOverview(
  events: AgentEvent[],
  projection?: ConversationProjection | null,
): SessionOverview | null {
  if (events.length === 0 && !projection) return null;

  const conversationId =
    projection?.conversation_id ??
    events.find((event) => event.conversation_id)?.conversation_id ??
    "—";
  const starts = events
    .filter((event) => event.type === "run.started")
    .sort((left, right) => Date.parse(left.occurred_at) - Date.parse(right.occurred_at));
  const firstStart = starts[0];
  const lastEvent = events.at(-1);
  const latestStart = starts.at(-1);
  const workspacePath =
    projection?.runs.at(-1)?.workspace_path ??
    stringValue(firstStart?.payload.workspace_path, ".");
  const workspaceRoot = stringValue(latestStart?.payload.workspace_root, "");
  const model =
    projection?.runs.at(-1)?.model ??
    (typeof firstStart?.payload.model === "string" ? firstStart.payload.model : null);

  let inputTokens = 0;
  let outputTokens = 0;
  let totalTokens = 0;
  let totalCostUsd = 0;
  for (const event of events) {
    if (event.type !== "model.completed") continue;
    const usage = parseUsage(event);
    if (!usage) continue;
    inputTokens += usage.inputTokens;
    outputTokens += usage.outputTokens;
    totalTokens += usage.totalTokens;
    if (usage.costUsd !== null) totalCostUsd += usage.costUsd;
  }

  const latestRun = projection?.runs.at(-1);
  const latestStatus = latestRun?.status ?? inferLatestStatus(events, starts.length);

  return {
    conversationId,
    workspacePath,
    workspaceRoot,
    startedAt: firstStart?.occurred_at ?? projection?.messages[0]?.occurred_at ?? "",
    endedAt: lastEvent?.occurred_at ?? null,
    runCount: projection?.runs.length ?? starts.length,
    messageCount: projection?.messages.length ?? countVisibleMessages(events),
    totalInputTokens: inputTokens,
    totalOutputTokens: outputTokens,
    totalTokens,
    totalCostUsd,
    latestStatus,
    model,
  };
}

export function buildConversationTurns(
  events: AgentEvent[],
  projection?: ConversationProjection | null,
): ConversationTurn[] {
  const starts = events
    .filter((event) => event.type === "run.started")
    .sort((left, right) => Date.parse(left.occurred_at) - Date.parse(right.occurred_at));
  const runIds = [...new Set(starts.map((event) => event.run_id))];
  const byRun = new Map<string, AgentEvent[]>();
  for (const event of events) {
    const bucket = byRun.get(event.run_id);
    if (bucket) bucket.push(event);
    else byRun.set(event.run_id, [event]);
  }
  for (const bucket of byRun.values()) {
    bucket.sort((left, right) => left.sequence - right.sequence);
  }

  const runProjection = new Map(projection?.runs.map((run) => [run.run_id, run]) ?? []);

  return runIds.map((runId, index) =>
    summarizeRun(
      index + 1,
      runId,
      byRun.get(runId) ?? [],
      runProjection.get(runId),
      projection?.messages,
    ),
  );
}

function summarizeRun(
  index: number,
  runId: string,
  events: AgentEvent[],
  runProjection?: ConversationProjection["runs"][number],
  messages?: ConversationProjection["messages"],
): ConversationTurn {
  const started = events.find((event) => event.type === "run.started");
  const completed = [...events].reverse().find((event) =>
    ["run.completed", "run.failed", "run.cancelled", "run.paused"].includes(event.type),
  );
  const assistantMessages = events
    .filter((event) => event.type === "message.completed" && event.payload.role === "assistant")
    .map((event) => stringValue(event.payload.content))
    .filter(Boolean);
  const deltaText = events
    .filter((event) => event.type === "message.delta" && event.payload.kind !== "reasoning")
    .map((event) => stringValue(event.payload.delta, ""))
    .join("");

  let inputTokens = 0;
  let outputTokens = 0;
  let totalTokens = 0;
  let costUsd = 0;
  let hasUsage = false;
  let provider: string | null = null;
  for (const event of events) {
    if (event.type !== "model.completed") continue;
    const usage = parseUsage(event);
    if (!usage) continue;
    inputTokens += usage.inputTokens;
    outputTokens += usage.outputTokens;
    totalTokens += usage.totalTokens;
    hasUsage = true;
    if (usage.costUsd !== null) costUsd += usage.costUsd;
    provider ??= extractProvider(event);
  }

  const toolDetails = summarizeToolDetails(events);
  const tools = toolDetails.map((tool) => ({
    name: tool.name,
    status: tool.status === "failed" ? "failed" as const : tool.status,
    outputPreview: tool.output ? truncate(tool.output, 240) : null,
  }));
  const steps = buildTranscriptSteps(events, started);
  const startedAt = started?.occurred_at ?? events[0]?.occurred_at ?? "";
  const endedAt = completed?.occurred_at ?? null;
  const durationMs =
    startedAt && endedAt ? Math.max(0, Date.parse(endedAt) - Date.parse(startedAt)) : null;

  return {
    index,
    runId,
    status: runProjection?.status ?? runStatus(completed?.type, started),
    startedAt,
    endedAt,
    durationMs,
    input: stringValue(
      started?.payload.input,
      findProjectedUserInput(messages, runId) ?? "—",
    ),
    output: pickOutput(events, completed, assistantMessages, deltaText, runProjection?.output ?? null),
    model:
      runProjection?.model ??
      (typeof started?.payload.model === "string" ? started.payload.model : null),
    provider,
    workspacePath:
      runProjection?.workspace_path ??
      stringValue(started?.payload.workspace_path, "."),
    inputTokens: hasUsage ? inputTokens : null,
    outputTokens: hasUsage ? outputTokens : null,
    totalTokens: hasUsage ? totalTokens : null,
    costUsd: costUsd > 0 ? costUsd : null,
    tools,
    toolDetails,
    steps,
    error:
      runProjection?.error ??
      (completed?.type === "run.failed" ? stringValue(completed.payload.error, "运行失败") : null),
    pausedReason: completed?.type === "run.paused" ? stringValue(completed.payload.reason, "paused") : null,
  };
}

function buildTranscriptSteps(
  events: AgentEvent[],
  started: AgentEvent | undefined,
): TranscriptStep[] {
  const steps: TranscriptStep[] = [];
  if (started) {
    steps.push({
      kind: "user",
      content: stringValue(started.payload.input, "—"),
      at: started.occurred_at,
    });
  }

  const pendingTools = new Map<string, ToolStepDetail>();

  for (const event of events) {
    if (event.type === "model.completed") {
      const toolCalls = extractToolCalls(event);
      const usage = parseUsage(event);
      const text = stringValue(event.payload.final_text, "") || null;
      if (toolCalls.length > 0 || text || usage) {
        steps.push({
          kind: "assistant",
          provider: extractProvider(event),
          model: extractModel(event),
          text,
          toolCalls,
          usage,
          at: event.occurred_at,
        });
      }
      continue;
    }

    if (event.type === "tool.started") {
      const call = event.payload.call;
      const detail = buildToolDetailFromCall(call, event.occurred_at, "running");
      pendingTools.set(detail.callId, detail);
      continue;
    }

    if (event.type === "tool.completed" || event.type === "tool.failed") {
      const call = event.payload.call;
      const callId = extractCallId(call) ?? event.id;
      const existing = pendingTools.get(callId);
      const detail: ToolStepDetail = {
        callId,
        name: existing?.name ?? extractCallName(call),
        arguments: existing?.arguments ?? extractCallArguments(call),
        output: toolOutput(event),
        isError: event.type === "tool.failed",
        status: event.type === "tool.failed" ? "failed" : "completed",
        at: event.occurred_at,
      };
      pendingTools.delete(callId);
      steps.push({ kind: "tool", step: detail });
    }
  }

  if (steps.length === 0 && events.length > 0) {
    const assistant = events.find(
      (event) => event.type === "message.completed" && event.payload.role === "assistant",
    );
    if (assistant) {
      steps.push({
        kind: "assistant",
        provider: null,
        model: null,
        text: stringValue(assistant.payload.content, ""),
        toolCalls: [],
        usage: null,
        at: assistant.occurred_at,
      });
    }
  }

  return steps;
}

function summarizeToolDetails(events: AgentEvent[]): ToolStepDetail[] {
  const byCallId = new Map<string, ToolStepDetail>();
  for (const event of events) {
    if (event.type === "tool.started") {
      const detail = buildToolDetailFromCall(event.payload.call, event.occurred_at, "running");
      byCallId.set(detail.callId, detail);
      continue;
    }
    if (event.type !== "tool.completed" && event.type !== "tool.failed") continue;
    const call = event.payload.call;
    const callId = extractCallId(call) ?? event.id;
    const existing = byCallId.get(callId);
    byCallId.set(callId, {
      callId,
      name: existing?.name ?? extractCallName(call),
      arguments: existing?.arguments ?? extractCallArguments(call),
      output: toolOutput(event),
      isError: event.type === "tool.failed",
      status: event.type === "tool.failed" ? "failed" : "completed",
      at: event.occurred_at,
    });
  }
  return [...byCallId.values()];
}

function buildToolDetailFromCall(
  call: unknown,
  at: string,
  status: ToolStepDetail["status"],
): ToolStepDetail {
  const callId = extractCallId(call) ?? at;
  return {
    callId,
    name: extractCallName(call),
    arguments: extractCallArguments(call),
    output: null,
    isError: false,
    status,
    at,
  };
}

function extractToolCalls(event: AgentEvent): ToolCallDetail[] {
  const raw = event.payload.tool_calls;
  if (!Array.isArray(raw)) return [];
  return raw
    .map((entry) => {
      if (!entry || typeof entry !== "object") return null;
      const record = entry as Record<string, unknown>;
      const callId = stringValue(record.call_id, "");
      const name = stringValue(record.name, "tool");
      if (!callId && !name) return null;
      return {
        callId: callId || name,
        name,
        arguments: extractCallArguments(record),
      };
    })
    .filter((entry): entry is ToolCallDetail => entry !== null);
}

function extractCallId(call: unknown): string | null {
  if (!call || typeof call !== "object") return null;
  const callId = (call as Record<string, unknown>).call_id;
  return typeof callId === "string" && callId ? callId : null;
}

function extractCallName(call: unknown): string {
  if (!call || typeof call !== "object") return "tool";
  return stringValue((call as Record<string, unknown>).name, "tool");
}

function extractCallArguments(call: unknown): Record<string, unknown> | null {
  if (!call || typeof call !== "object") return null;
  const args = (call as Record<string, unknown>).arguments;
  if (!args || typeof args !== "object" || Array.isArray(args)) return null;
  return args as Record<string, unknown>;
}

function parseUsage(event: AgentEvent): UsageDetail | null {
  const usage = event.payload.usage;
  if (!usage || typeof usage !== "object") return null;
  const record = usage as Record<string, unknown>;
  const inputTokens = numberValue(record.input_tokens) ?? 0;
  const outputTokens = numberValue(record.output_tokens) ?? 0;
  const totalTokens = numberValue(record.total_tokens) ?? inputTokens + outputTokens;
  const parsedCost = Number(event.payload.estimated_cost_usd ?? NaN);
  return {
    inputTokens,
    outputTokens,
    totalTokens,
    costUsd: Number.isFinite(parsedCost) ? parsedCost : null,
  };
}

function extractProvider(event: AgentEvent): string | null {
  const metadata = event.payload.provider_metadata;
  if (metadata && typeof metadata === "object") {
    const provider = (metadata as Record<string, unknown>).provider;
    if (typeof provider === "string" && provider) return provider;
  }
  const route = event.payload.model_route_provider;
  return typeof route === "string" && route ? route : null;
}

function extractModel(event: AgentEvent): string | null {
  const route = event.payload.model_route_model;
  if (typeof route === "string" && route) return route;
  return null;
}

function runStatus(
  completedType: string | undefined,
  started: AgentEvent | undefined,
): string {
  if (completedType === "run.completed") return "completed";
  if (completedType === "run.failed") return "failed";
  if (completedType === "run.cancelled") return "cancelled";
  if (completedType === "run.paused") return "paused";
  return started ? "running" : "unknown";
}

function pickOutput(
  events: AgentEvent[],
  completed: AgentEvent | undefined,
  assistantMessages: string[],
  deltaText: string,
  projectedOutput: string | null,
): string {
  if (projectedOutput) return projectedOutput;
  if (completed?.type === "run.completed") {
    const output = stringValue(completed.payload.output, "");
    if (output) return output;
  }
  if (assistantMessages.length > 0) return assistantMessages.join("\n\n");
  if (deltaText) return deltaText;
  if (completed?.type === "run.failed") return stringValue(completed.payload.error, "运行失败");
  if (completed?.type === "run.cancelled") return "运行已取消";
  if (completed?.type === "run.paused") return "等待用户操作";
  const approval = events.find((event) => event.type === "tool.approval_required");
  if (approval) {
    const preview = approval.payload.preview;
    if (preview && typeof preview === "object") {
      return stringValue((preview as Record<string, unknown>).summary, "等待审批");
    }
  }
  return "—";
}

function inferLatestStatus(events: AgentEvent[], runCount: number): string {
  const last = [...events].reverse().find((event) =>
    ["run.completed", "run.failed", "run.cancelled", "run.paused", "run.started"].includes(event.type),
  );
  if (!last) return runCount > 0 ? "loaded" : "idle";
  if (last.type === "run.started") return "running";
  return last.type.slice(4);
}

function countVisibleMessages(events: AgentEvent[]): number {
  const userRuns = events.filter((event) => event.type === "run.started").length;
  const assistantMessages = events.filter(
    (event) => event.type === "message.completed" && event.payload.role === "assistant",
  ).length;
  return userRuns + assistantMessages;
}

function findProjectedUserInput(
  messages: ConversationProjection["messages"] | undefined,
  runId: string,
): string | null {
  const match = messages?.find((message) => message.run_id === runId && message.role === "user");
  return match?.content ?? null;
}

function toolOutput(event: AgentEvent): string | null {
  if (typeof event.payload.output === "string") return event.payload.output;
  if (typeof event.payload.error_summary === "string") return event.payload.error_summary;
  if (typeof event.payload.error === "string") return event.payload.error;
  return null;
}

function truncate(value: string, max: number): string {
  return value.length <= max ? value : `${value.slice(0, max)}…`;
}

export function formatTurnDuration(durationMs: number | null): string {
  if (durationMs === null) return "—";
  if (durationMs < 1000) return `${durationMs} ms`;
  return `${(durationMs / 1000).toFixed(1)} s`;
}

export function formatTurnCost(costUsd: number | null): string {
  return costUsd === null ? "—" : `$${costUsd.toFixed(6)}`;
}

export function formatUsageLine(usage: UsageDetail | null): string {
  if (!usage) return "—";
  const cost = usage.costUsd === null ? "—" : formatTurnCost(usage.costUsd);
  return `↑${usage.inputTokens} ↓${usage.outputTokens} · ${usage.totalTokens} tok · ${cost}`;
}

export function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
