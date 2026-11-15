import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import type { AgentEvent, ArtifactMetadata } from "./protocol";

const event = (type: string, sequence: number, payload: Record<string, unknown>): AgentEvent => ({
  id: `event-${sequence}`,
  run_id: "run-1",
  conversation_id: "conversation-1",
  parent_run_id: null,
  parent_event_id: sequence === 1 ? null : `event-${sequence - 1}`,
  model_call_id: null,
  approval_id: type === "tool.approval_required" ? "approval-1" : null,
  artifact_id: null,
  sequence,
  type,
  sensitivity: type === "tool.approval_required" ? "restricted" : "sensitive",
  payload,
  occurred_at: `2026-09-14T00:00:0${sequence}Z`,
  schema_version: 17,
});

const events = [
  event("run.started", 1, { input: "private task" }),
  event("model.completed", 2, {
    usage: { total_tokens: 12 },
    estimated_cost_usd: "0.000123",
  }),
  event("tool.approval_required", 3, {
    stage: "approval",
    risk_level: "R2",
    preview: {
      summary: "Write report.txt",
      details: { path: "report.txt" },
      diff: "+safe content",
      action_digest: "a".repeat(64),
    },
  }),
  event("run.paused", 4, { reason: "tool_approval_required" }),
  event("tool.completed", 5, {
    call: { call_id: "git-diff", name: "inspect_git_changes", arguments: {} },
    output: JSON.stringify({
      status: [{ code: " M", path: "calculator.py" }],
      diff: "-    return sum(values) + 1\n+    return sum(values)",
      truncated: false,
    }),
  }),
];

const artifact: ArtifactMetadata = {
  artifact_id: `sha256:${"b".repeat(64)}`,
  sha256: "b".repeat(64),
  total_bytes: 42,
  media_type: "text/plain",
  filename: "report.txt",
  source_kind: "workspace_file",
  source_call_id: "call-1",
  derived_from: [],
  event_id: "artifact-event",
  run_id: "run-1",
  conversation_id: "conversation-1",
  sensitivity: "sensitive",
  created_at: "2026-09-14T00:00:04Z",
};

describe("observability workbench", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads a conversation and renders timeline, trace and artifact views", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/v1/protocol") {
        return Response.json({
          api_version: "1",
          event_schema_version: 21,
          minimum_readable_event_schema_version: 1,
          transports: ["http", "sse", "websocket"],
          compatibility_policy: "additive",
        });
      }
      if (path === "/v1/capabilities") {
        return Response.json({
          provider: "demo",
          default_model: "demo-model",
          workspace: "D:/observed-workspace",
        });
      }
      if (path === "/v1/tools") {
        return Response.json([
          { name: "echo", description: "Return text", input_schema: { type: "object" } },
        ]);
      }
      if (path.startsWith("/v1/conversations/recent")) {
        return Response.json([
          {
            conversation_id: "conversation-1",
            latest_run_id: "run-1",
            status: "paused",
            model: "demo-model",
            workspace_path: "./workspace",
            message_count: 2,
            preview: "private task",
          },
        ]);
      }
      if (path.includes("/timeline")) {
        expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer page-token");
        return Response.json(events);
      }
      if (path === "/v1/conversations/conversation-1") {
        expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer page-token");
        return Response.json({
          conversation: {
            conversation_id: "conversation-1",
            runs: [
              {
                run_id: "run-1",
                parent_run_id: null,
                status: "paused",
                model: "demo-model",
                workspace_path: "./workspace",
                output: "Write report.txt",
                error: null,
              },
            ],
            messages: [
              {
                event_id: "event-1",
                run_id: "run-1",
                role: "user",
                content: "private task",
                occurred_at: "2026-09-14T00:00:01Z",
              },
            ],
            undone_run_ids: [],
          },
          events,
        });
      }
      if (path.endsWith("/preview")) {
        return Response.json({
          metadata: {
            ...artifact,
            derived_from: [
              {
                path: "attachments/source.csv",
                artifact_id: `sha256:${"d".repeat(64)}`,
                sha256: "d".repeat(64),
              },
            ],
          },
          content: "artifact preview",
          returned_bytes: 16,
          truncated: false,
          binary: false,
          preview_kind: "text",
        });
      }
      if (path.includes("/artifacts")) return Response.json([artifact]);
      if (path.includes("/sources")) {
        return Response.json([
          {
            source_id: `sha256:${"c".repeat(64)}`,
            url: "https://source.example/article",
            kind: "page_read",
            status: "read",
            tool: "web_fetch",
            call_id: "fetch-1",
            title: "Primary source",
            snippet: "Approved evidence",
            rank: 1,
            status_code: 200,
            failure_type: null,
            first_observed_at: "2026-09-14T00:00:02Z",
            last_observed_at: "2026-09-14T00:00:03Z",
            sensitivity: "sensitive",
          },
        ]);
      }
      if (path.includes("/v1/observability")) {
        return Response.json({
          spans: [
            {
              trace_id: "1".repeat(32),
              span_id: "2".repeat(16),
              parent_span_id: null,
              name: "agent.run",
              started_at: "2026-09-14T00:00:00Z",
              ended_at: "2026-09-14T00:00:04Z",
              duration_ms: 4000,
              status: "ok",
              attributes: { "agent.run.id": "run-1" },
            },
            {
              trace_id: "1".repeat(32),
              span_id: "3".repeat(16),
              parent_span_id: "2".repeat(16),
              name: "agent.model.generate",
              started_at: "2026-09-14T00:00:01Z",
              ended_at: "2026-09-14T00:00:03Z",
              duration_ms: 2000,
              status: "ok",
              attributes: { "agent.model.call.id": "model-1" },
            },
          ],
          latency: [
            { name: "agent.run", count: 2, error_count: 0, p50_ms: 3100, p95_ms: 4000 },
            { name: "agent.model.generate", count: 1, error_count: 0, p50_ms: 2000, p95_ms: 2000 },
          ],
        });
      }
      throw new Error(`Unexpected request: ${path}`);
    });
    vi.stubGlobal("fetch", fetcher);
    render(<App />);

    fireEvent.click(screen.getByText("连接设置"));
    fireEvent.change(screen.getByLabelText("访问令牌"), { target: { value: "page-token" } });
    await screen.findByText("API 1 · Event 21");
    expect(screen.getByText("最近 100 个系统会话；筛选仅作用于已加载列表。")).toBeInTheDocument();
    expect(screen.queryByText("D:/observed-workspace")).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("刷新时显示 restricted 事件"));
    fireEvent.click(await screen.findByText("private task"));

    const pipelinePanel = await screen.findByRole("region", { name: "执行链路" });
    expect(pipelinePanel).toHaveTextContent("private task");
    expect(pipelinePanel).toHaveTextContent("1. 用户输入");
    expect(screen.queryByRole("region", { name: "Trace 时间线" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /5. 工具调用/ }));
    expect(screen.getByRole("region", { name: "步骤详情" })).toHaveTextContent("Write report.txt");
    fireEvent.click(screen.getByRole("button", { name: /4. LLM 响应/ }));
    fireEvent.click(screen.getByRole("button", { name: "元信息" }));
    expect(screen.getByRole("region", { name: "步骤详情" })).toHaveTextContent("12 tok");
    expect(screen.getByRole("region", { name: "步骤详情" })).toHaveTextContent("$0.000123");
    fireEvent.click(screen.getByRole("button", { name: "耗时与 Trace" }));
    const tracePanel = await screen.findByRole("region", { name: "Trace 时间线" });
    expect(tracePanel).toHaveTextContent("agent.run");
    expect(tracePanel).toHaveTextContent("agent.model.generate");
    expect(tracePanel).toHaveTextContent("agent.model.generate");
    expect(tracePanel).toHaveTextContent("1 个低敏属性");
    // The nested DOM supplies trace depth; inline depth-based margins compound it.
    expect(tracePanel.querySelectorAll('.trace-node > .trace-node')).toHaveLength(1);
    expect(tracePanel.querySelector('.trace-node > .trace-node')).not.toHaveAttribute("style");
    fireEvent.click(screen.getByRole("button", { name: "来源与文件" }));
    expect(screen.getByRole("region", { name: "外部来源" })).toHaveTextContent("Approved evidence");
    expect(screen.getByRole("region", { name: "归档文件" })).toHaveTextContent("report.txt");
    expect(screen.getByTitle(artifact.artifact_id)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Primary source" })).toHaveAttribute(
      "href",
      "https://source.example/article",
    );
    expect(screen.getByRole("region", { name: "代码变更" })).toHaveTextContent(
      "return sum(values)",
    );
    fireEvent.click(screen.getByText("预览"));
    await screen.findByText("artifact preview");
    expect(screen.getByText("基于 1 个输入生成")).toBeInTheDocument();
    expect(screen.getByText("attachments/source.csv")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "原始记录" }));
    expect(document.querySelectorAll('.metric')).toHaveLength(7);
    expect(document.querySelector('.session-grid')).toHaveTextContent("demo-model");
    expect(screen.getAllByText("restricted").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "API 收发" }));
    expect(screen.getByRole("region", { name: "实际 API 收发记录" })).toBeVisible();
    expect(screen.queryByRole("region", { name: "执行链路" })).not.toBeInTheDocument();
    expect(screen.getByText(/已加载 \d+ 条 AgentEvent/)).toBeInTheDocument();
    expect(localStorage.length).toBe(0);
  });
});
