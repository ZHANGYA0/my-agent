import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ExecutionExplorer, stageTiming } from "./ExecutionExplorer";
import type { PipelineStage, RunPipeline } from "./executionPipeline";

const stages: PipelineStage[] = Array.from({ length: 121 }, (_, index) => ({
  id: `stage-${index}`, category: index % 2 ? "tool" : "llm", label: `Step ${index}`,
  subtitle: index % 2 ? "web_fetch" : "model", occurredAt: "2026-10-18T00:00:00Z", sequence: index + 1,
  status: index === 120 ? "error" : "ok", sensitivity: "sensitive", eventTypes: [], events: [], highlights: [],
  body: { kind: "text", text: `Full detail ${index}` },
}));
const run: RunPipeline = { index: 1, runId: "run-1", status: "completed", input: "Test question", output: "Full answer",
  model: "demo", workspacePath: "workspace", startedAt: "2026-10-18T00:00:00Z", endedAt: null,
  preTurnStages: [], turns: [{ turnNumber: 1, turnId: "turn-1", stages }], orphanStages: [], terminalStages: [] };
const draw = (stage: PipelineStage) => <p>{stage.body.kind === "text" ? stage.body.text : ""}</p>;

describe("execution explorer", () => {
  afterEach(cleanup);
  it("defaults to overview and mounts only the selected full detail, with paginated steps", () => {
    render(<ExecutionExplorer runs={[run]} renderStage={draw} />);
    expect(screen.getByText("Full answer")).toBeInTheDocument();
    expect(screen.queryByText("Full detail 0")).not.toBeInTheDocument();
    const list = screen.getByRole("region", { name: "执行步骤列表" });
    expect(within(list).getAllByRole("button", { pressed: false })).toHaveLength(50);
    fireEvent.click(screen.getByRole("button", { name: /Step 0 / }));
    expect(screen.getByText("Full detail 0")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "下一步" }));
    expect(screen.getByText("Full detail 1")).toBeInTheDocument();
    expect(screen.queryByText("Full detail 0")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "下一页步骤" }));
    expect(screen.getByRole("button", { name: /Step 50 / })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Step 0 / })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "下一页步骤" }));
    fireEvent.click(screen.getByRole("button", { name: /Step 120 / }));
    expect(screen.getByText("Full detail 120")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "下一步" })).toBeDisabled();
  });

  it("filters errors and tool names without showing a stale unrelated detail", () => {
    render(<ExecutionExplorer runs={[run]} renderStage={draw} />);
    fireEvent.click(screen.getByRole("button", { name: /Step 0 / }));
    fireEvent.change(screen.getByLabelText("步骤筛选"), { target: { value: "errors" } });
    expect(screen.queryByText("Full detail 0")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Step 120 / })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("步骤筛选"), { target: { value: "tool" } });
    fireEvent.change(screen.getByLabelText("查找步骤"), { target: { value: "web_fetch" } });
    expect(screen.getByRole("region", { name: "执行步骤列表" })).toHaveTextContent("60 / 121");
    fireEvent.change(screen.getByLabelText("查找步骤"), { target: { value: "missing" } });
    expect(screen.getByText("没有符合筛选条件的步骤。")).toBeInTheDocument();
  });

  it("switches runs and clears the previous selection; empty datasets are safe", () => {
    const { rerender } = render(<ExecutionExplorer runs={[run, { ...run, index: 2, runId: "run-2", input: "Second question", output: "Second answer" }]} renderStage={draw} />);
    fireEvent.click(screen.getByRole("button", { name: /Step 0 / }));
    fireEvent.change(screen.getByLabelText("选择运行"), { target: { value: "run-2" } });
    expect(screen.getByText("Second answer")).toBeInTheDocument();
    expect(screen.queryByText("Full detail 0")).not.toBeInTheDocument();
    rerender(<ExecutionExplorer runs={[]} renderStage={draw} />);
    expect(screen.getByText("选择会话后，在这里查看执行步骤。")).toBeInTheDocument();
  });

  it("collapses turn groups and changes the time-axis view without losing the selected detail", () => {
    render(<ExecutionExplorer runs={[run]} renderStage={draw} />);
    fireEvent.click(screen.getByRole("button", { name: /Step 0 / }));
    fireEvent.click(screen.getByRole("button", { name: /▾ Turn 1/ }));
    expect(screen.queryByRole("button", { name: /Step 0 / })).not.toBeInTheDocument();
    expect(screen.getByText("Full detail 0")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "事件时间轴" }));
    expect(screen.getByText(/事件跨度不等于网络请求耗时/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /▸ Turn 1/ }));
    expect(screen.getByRole("button", { name: /Step 0 / })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "执行树" }));
    expect(screen.getByText("Full detail 0")).toBeInTheDocument();
  });

  it("does not invent latency from a lone timestamp or from missing timing data", () => {
    expect(stageTiming(stages[0], run)).toEqual({ offset: 0, duration: null });
    expect(stageTiming({ ...stages[0], occurredAt: "missing" }, run)).toEqual({ offset: null, duration: null });
    expect(stageTiming(stages[0], { ...run, startedAt: "missing" })).toEqual({ offset: null, duration: null });
  });
});
