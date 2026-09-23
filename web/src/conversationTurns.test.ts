import { describe, expect, it } from "vitest";

import {
  buildConversationTurns,
  buildSessionOverview,
  formatUsageLine,
} from "./conversationTurns";
import type { AgentEvent } from "./protocol";

const event = (type: string, sequence: number, payload: Record<string, unknown>, runId = "run-1"): AgentEvent => ({
  id: `event-${sequence}`,
  run_id: runId,
  conversation_id: "conversation-1",
  parent_run_id: null,
  parent_event_id: sequence === 1 ? null : `event-${sequence - 1}`,
  model_call_id: null,
  approval_id: null,
  artifact_id: null,
  sequence,
  type,
  sensitivity: "sensitive",
  payload,
  occurred_at: `2026-09-14T00:00:0${Math.min(sequence, 9)}Z`,
  schema_version: 17,
});

describe("buildConversationTurns", () => {
  it("groups a run into input and assistant output", () => {
    const turns = buildConversationTurns([
      event("run.started", 1, { input: "hi", model: "deepseek-v4-pro", workspace_path: "D:/my-agent" }),
      event("message.delta", 2, { delta: "Hel" }),
      event("message.delta", 3, { delta: "lo" }),
      event("message.completed", 4, { role: "assistant", content: "Hello" }),
      event("model.completed", 5, {
        final_text: "Hello",
        usage: { input_tokens: 10, output_tokens: 5, total_tokens: 15 },
        estimated_cost_usd: "0.000010",
        provider_metadata: { provider: "deepseek" },
      }),
      event("run.completed", 6, { output: "Hello" }),
    ]);

    expect(turns).toHaveLength(1);
    expect(turns[0]?.input).toBe("hi");
    expect(turns[0]?.output).toBe("Hello");
    expect(turns[0]?.model).toBe("deepseek-v4-pro");
    expect(turns[0]?.provider).toBe("deepseek");
    expect(turns[0]?.workspacePath).toBe("D:/my-agent");
    expect(turns[0]?.totalTokens).toBe(15);
    expect(turns[0]?.status).toBe("completed");
    expect(turns[0]?.steps[0]).toMatchObject({ kind: "user", content: "hi" });
    expect(turns[0]?.steps[1]).toMatchObject({ kind: "assistant", text: "Hello" });
  });

  it("does not mix reasoning deltas into assistant output", () => {
    const turns = buildConversationTurns([
      event("run.started", 1, { input: "hi", model: "deepseek-v4-pro" }),
      event("message.delta", 2, { delta: "thinking...", kind: "reasoning" }),
      event("message.delta", 3, { delta: "Hello" }),
      event("message.completed", 4, { role: "assistant", content: "Hello" }),
      event("run.completed", 5, { output: "Hello" }),
    ]);

    expect(turns[0]?.output).toBe("Hello");
  });

  it("orders multiple runs in a conversation", () => {
    const turns = buildConversationTurns([
      event("run.started", 1, { input: "first" }, "run-a"),
      event("run.completed", 2, { output: "one" }, "run-a"),
      event("run.started", 1, { input: "second" }, "run-b"),
      event("run.completed", 2, { output: "two" }, "run-b"),
    ]);

    expect(turns.map((turn) => turn.input)).toEqual(["first", "second"]);
    expect(turns.map((turn) => turn.output)).toEqual(["one", "two"]);
  });

  it("captures tool arguments and full output in transcript steps", () => {
    const turns = buildConversationTurns([
      event("run.started", 1, { input: "inspect git" }),
      event("model.completed", 2, {
        tool_calls: [{ call_id: "call-1", name: "inspect_git_changes", arguments: { path: "." } }],
        usage: { input_tokens: 3, output_tokens: 7, total_tokens: 10 },
        estimated_cost_usd: "0.000001",
      }),
      event("tool.started", 3, {
        call: { call_id: "call-1", name: "inspect_git_changes", arguments: { path: "." } },
      }),
      event("tool.completed", 4, {
        call: { call_id: "call-1", name: "inspect_git_changes" },
        output: '{"diff":"+change"}',
      }),
      event("model.completed", 5, {
        final_text: "done",
        usage: { input_tokens: 20, output_tokens: 4, total_tokens: 24 },
        estimated_cost_usd: "0.000002",
      }),
      event("run.completed", 6, { output: "done" }),
    ]);

    const toolStep = turns[0]?.steps.find((step) => step.kind === "tool");
    expect(toolStep?.kind).toBe("tool");
    if (toolStep?.kind === "tool") {
      expect(toolStep.step.arguments).toEqual({ path: "." });
      expect(toolStep.step.output).toBe('{"diff":"+change"}');
    }
    expect(formatUsageLine(turns[0]?.steps[1]?.kind === "assistant" ? turns[0].steps[1].usage : null)).toContain("10 tok");
  });
});

describe("buildSessionOverview", () => {
  it("summarizes workspace, tokens, and cost across a conversation", () => {
    const overview = buildSessionOverview([
      event("run.started", 1, {
        input: "hi",
        model: "demo",
        workspace_path: "D:/workspace",
        workspace_root: "D:/workspace",
      }),
      event("model.completed", 2, {
        usage: { input_tokens: 10, output_tokens: 5, total_tokens: 15 },
        estimated_cost_usd: "0.000010",
      }),
      event("run.completed", 3, { output: "Hello" }),
    ]);

    expect(overview).toMatchObject({
      conversationId: "conversation-1",
      workspacePath: "D:/workspace",
      workspaceRoot: "D:/workspace",
      runCount: 1,
      totalTokens: 15,
      totalCostUsd: 0.00001,
      model: "demo",
    });
  });
});
