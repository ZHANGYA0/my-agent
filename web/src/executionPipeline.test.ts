import { describe, expect, it } from "vitest";

import { buildExecutionPipeline, countPipelineStages } from "./executionPipeline";
import type { AgentEvent } from "./protocol";

const event = (
  type: string,
  sequence: number,
  payload: Record<string, unknown>,
  extras: Partial<AgentEvent> = {},
): AgentEvent => ({
  id: `event-${sequence}`,
  run_id: extras.run_id ?? "run-1",
  conversation_id: "conversation-1",
  parent_run_id: null,
  parent_event_id: sequence === 1 ? null : `event-${sequence - 1}`,
  model_call_id: extras.model_call_id ?? null,
  approval_id: null,
  artifact_id: null,
  sequence,
  type,
  sensitivity: "sensitive",
  payload,
  occurred_at: `2026-09-14T00:00:0${Math.min(sequence, 9)}Z`,
  schema_version: 17,
});

describe("buildExecutionPipeline", () => {
  it("orders the full run lifecycle from user input through tool result", () => {
    const pipeline = buildExecutionPipeline([
      event("run.started", 1, {
        input: "inspect git",
        instructions: "You are a coding agent.",
        model: "demo",
        workspace_path: "./ws",
      }),
      event("context.window_selected", 2, {
        turn: 1,
        turn_id: "turn-1",
        strategy: "segmented_summary_recent_raw_v1",
        prior_items_available: 4,
        prior_items_selected: 2,
        dropped_items: 2,
        estimated_input_tokens: 1200,
      }),
      event("turn.started", 3, { turn: 1, turn_id: "turn-1" }),
      event("model.started", 4, { provider: "demo", model: "demo", item_count: 3 }, { model_call_id: "mc-1" }),
      event("model.completed", 5, {
        tool_calls: [{ call_id: "call-1", name: "inspect_git_changes", arguments: { path: "." } }],
        usage: { input_tokens: 10, output_tokens: 5, total_tokens: 15 },
        estimated_cost_usd: "0.000010",
      }, { model_call_id: "mc-1" }),
      event("tool.proposed", 6, { call: { call_id: "call-1", name: "inspect_git_changes", arguments: { path: "." } } }),
      event("tool.started", 7, { call: { call_id: "call-1", name: "inspect_git_changes", arguments: { path: "." } } }),
      event("tool.completed", 8, {
        call: { call_id: "call-1", name: "inspect_git_changes" },
        output: '{"diff":"+change"}',
      }),
      event("turn.completed", 9, { turn: 1, outcome: "tool_calls" }),
      event("run.completed", 10, { output: "done" }),
    ], [{ name: "inspect_git_changes", description: "Inspect git", input_schema: { type: "object" } }]);

    expect(pipeline).toHaveLength(1);
    const run = pipeline[0]!;
    expect(run.input).toBe("inspect git");
    expect(run.turns).toHaveLength(1);
    const labels = [
      ...run.preTurnStages.map((stage) => stage.label),
      ...run.turns[0]!.stages.map((stage) => stage.label),
      ...run.terminalStages.map((stage) => stage.label),
    ];
    expect(labels).toEqual([
      "1. 用户输入",
      "2. 上下文组装",
      "Turn 1",
      "3. 输入 LLM",
      "4. LLM 响应（工具调用）",
      "5. 工具调用",
      "6. 工具结果",
      "轮次结束",
      "Run 结束",
    ]);
    expect(countPipelineStages(run)).toBe(9);
    const llmInput = run.turns[0]!.stages.find((stage) => stage.label === "3. 输入 LLM");
    expect(llmInput?.body.kind).toBe("llm_request");
    if (llmInput?.body.kind === "llm_request") {
      expect(llmInput.body.recorded).toBe(false);
      expect(llmInput.body.instructions).toBe("You are a coding agent.");
      expect(llmInput.body.items).toEqual([
        expect.objectContaining({ kind: "message", role: "user", content: "inspect git" }),
      ]);
      expect(llmInput.body.tools).toEqual([
        expect.objectContaining({ name: "inspect_git_changes" }),
      ]);
    }
    const recorded = buildExecutionPipeline([
      event("run.started", 1, { input: "hello", instructions: "be brief", model: "demo" }),
      event("turn.started", 2, { turn: 1, turn_id: "turn-1" }),
      event("model.started", 3, {
        provider: "demo",
        model: "demo",
        item_count: 1,
        request: {
          instructions: "be brief",
          items: [{ kind: "message", role: "user", content: "hello" }],
          tools: [{ name: "echo", description: "Echo text", input_schema: { type: "object" } }],
        },
      }, { model_call_id: "mc-recorded" }),
    ]);
    const recordedInput = recorded[0]!.turns[0]!.stages.find((stage) => stage.label === "3. 输入 LLM");
    expect(recordedInput?.body.kind).toBe("llm_request");
    if (recordedInput?.body.kind === "llm_request") {
      expect(recordedInput.body.recorded).toBe(true);
      expect(recordedInput.body.instructions).toBe("be brief");
      expect(recordedInput.body.tools[0]?.name).toBe("echo");
    }
    const toolResult = run.turns[0]!.stages.find((stage) => stage.label === "6. 工具结果");
    expect(toolResult?.body.kind).toBe("tool");
    if (toolResult?.body.kind === "tool") {
      expect(toolResult.body.output).toContain("+change");
    }
  });
});
