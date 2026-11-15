import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { AgentApi } from "./api";
import { GaiaBrowser } from "./GaiaBrowser";
import type { GaiaAttempt, GaiaPage } from "./gaiaRecords";
import type { AgentEvent } from "./protocol";
import { GaiaStageDetail } from "./GaiaStageDetail";
import { buildExecutionPipeline } from "./executionPipeline";

const attempt: GaiaAttempt = {
  attempt_id: "attempt-a", task_id: "task-1", level: 2, batch: "batch-a", batch_id: "0:batch-a",
  conversation_id: "conversation-1", run_id: "run-1", question: "Which train arrived?", model: "demo",
  provider: "demo", started_at: "2026-10-18T00:00:00Z", updated_at: "2026-10-18T00:00:10Z",
  status: "completed", original_score: false, event_count: 4, run_count: 1,
};
const event = (type: string, sequence: number, payload: Record<string, unknown>): AgentEvent => ({
  id: `event-${sequence}`, run_id: "run-1", conversation_id: "conversation-1", parent_run_id: null,
  parent_event_id: null, model_call_id: type.startsWith("model.") ? "call-1" : null,
  approval_id: null, artifact_id: null, sequence, type, sensitivity: "sensitive", payload,
  occurred_at: `2026-10-18T00:00:0${sequence}Z`, schema_version: 21,
});

describe("GAIA history workbench", () => {
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("keeps attempts separate, supports server pagination and level filtering", async () => {
    const api = new AgentApi("");
    const list = vi.spyOn(api, "gaiaAttempts").mockImplementation(async params => ({
      items: [{ ...attempt, attempt_id: params.get("offset") === "10" ? "attempt-b" : "attempt-a" }],
      total: 51, offset: Number(params.get("offset")), has_more: params.get("offset") === "0",
      batches: [["0:batch-a", "batch-a"]], issues: [],
    }));
    const select = vi.fn();
    render(<GaiaBrowser api={api} onSelect={select} />);
    fireEvent.click(await screen.findByText("Which train arrived?"));
    expect(select).toHaveBeenCalledWith("attempt-a");
    fireEvent.click(screen.getByRole("button", { name: "下一页记录" }));
    await waitFor(() => expect(list.mock.calls.at(-1)?.[0].get("offset")).toBe("10"));
    expect(list.mock.calls.at(-1)?.[0].get("limit")).toBe("10");
    fireEvent.click(await screen.findByText("Which train arrived?"));
    expect(select).toHaveBeenLastCalledWith("attempt-b");
    fireEvent.change(screen.getByLabelText("GAIA 级别"), { target: { value: "2" } });
    await waitFor(() => expect(list.mock.calls.at(-1)?.[0].get("level")).toBe("2"));
    expect(list.mock.calls.at(-1)?.[0].get("offset")).toBe("0");
    fireEvent.change(screen.getByLabelText("搜索 GAIA 记录"), { target: { value: "train" } });
    fireEvent.click(screen.getByRole("button", { name: "搜索" }));
    await waitFor(() => expect(list.mock.calls.at(-1)?.[0].get("query")).toBe("train"));
  });

  it("keeps sidebar filters and loaded records when collapsing and expanding navigation", async () => {
    const api = new AgentApi("");
    const list = vi.spyOn(api, "gaiaAttempts").mockResolvedValue({
      items: [attempt], total: 1, offset: 0, has_more: false,
      batches: [["0:batch-a", "batch-a"]], issues: [],
    });
    render(<GaiaBrowser api={api} onSelect={vi.fn()} />);
    await screen.findByText("Which train arrived?");
    expect(screen.getByLabelText("GAIA 级别").closest(".record-sidebar")).not.toBeNull();
    expect(screen.getByLabelText("搜索 GAIA 记录").closest(".record-main")).not.toBeNull();
    fireEvent.change(screen.getByLabelText("GAIA 级别"), { target: { value: "2" } });
    await waitFor(() => expect(list.mock.calls.at(-1)?.[0].get("level")).toBe("2"));
    await screen.findByText("Which train arrived?");
    const requests = list.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "收起导航与筛选" }));
    expect(screen.getByRole("button", { name: "展开导航与筛选" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByLabelText("GAIA 级别")).not.toBeVisible();
    expect(screen.getByLabelText("GAIA 级别")).toHaveValue("2");
    expect(screen.getByText("Which train arrived?")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "展开导航与筛选" }));
    expect(screen.getByLabelText("GAIA 级别")).toBeVisible();
    expect(list).toHaveBeenCalledTimes(requests);
  });

  it("marks retained rows busy during a reload and does not leave stale rows after failure", async () => {
    const api = new AgentApi("");
    const list = vi.spyOn(api, "gaiaAttempts").mockResolvedValue({ items: [attempt], total: 1,
      offset: 0, has_more: false, batches: [], issues: [] });
    render(<GaiaBrowser api={api} onSelect={vi.fn()} />);
    await screen.findByText("Which train arrived?");
    let fail!: (reason: Error) => void;
    list.mockReturnValueOnce(new Promise<GaiaPage>((_, reject) => { fail = reject; }));
    fireEvent.click(screen.getByRole("button", { name: "刷新 GAIA 索引" }));
    expect(screen.getByRole("button", { name: /Which train arrived/ })).toBeDisabled();
    expect(screen.getByLabelText("GAIA 测试记录")).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status").closest(".section-heading")).not.toBeNull();
    fail(new Error("index unavailable"));
    expect(await screen.findByRole("alert")).toHaveTextContent("index unavailable");
    expect(screen.getByRole("alert").closest(".conversation-list")).not.toBeNull();
    expect(screen.queryByText("Which train arrived?")).not.toBeInTheDocument();
    expect(screen.getByLabelText("GAIA 测试记录")).toHaveAttribute("aria-busy", "false");
  });

  it("opens saved steps without running an agent, loads full requests only on selection", async () => {
    const events = [
      event("run.started", 1, { input: "Which train arrived?", model: "demo", workspace_path: "history" }),
      { ...event("model.started", 2, { model: "demo", item_count: 1 }), archive_payload_deferred: true },
      event("model.completed", 3, { final_text: "saved model answer", tool_calls: [], usage: { total_tokens: 14 } }),
      event("run.completed", 4, { output: "saved final answer" }),
    ];
    const paths: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input); paths.push(path);
      expect(init?.method ?? "GET").toBe("GET");
      if (path === "/v1/protocol") return Response.json({ api_version: "1", event_schema_version: 21 });
      if (path === "/v1/tools" || path.startsWith("/v1/conversations/recent")) return Response.json([]);
      if (path.startsWith("/v1/gaia/attempts?")) {
        const offset = Number(new URL(path, "http://localhost").searchParams.get("offset"));
        return Response.json({ items: [attempt], total: 51, offset, has_more: offset === 0,
          batches: [["0:batch-a", "batch-a"]], issues: [] });
      }
      if (path.includes("/sources") || path.includes("/artifacts")) return Response.json([]);
      if (path.includes("/events/event-2")) return Response.json({ ...events[1], archive_payload_deferred: false,
        payload: { model: "demo", request: { instructions: "FULL HISTORICAL INSTRUCTIONS", tools: [],
          items: [{ kind: "message", role: "user", content: "Which train arrived?" }] } },
      });
      if (path.startsWith("/v1/gaia/attempts/attempt-a?")) return Response.json({
        attempt, events, manifest: { model: "demo" }, result: { correct: false }, deferred_count: 1, warnings: [],
      });
      throw new Error(`Unexpected request: ${path}`);
    }));
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "GAIA 评测" }));
    await screen.findByText("Which train arrived?");
    fireEvent.change(screen.getByLabelText("搜索 GAIA 记录"), { target: { value: "train" } });
    fireEvent.submit(screen.getByLabelText("搜索 GAIA 记录").closest("form")!);
    await waitFor(() => expect(screen.getByRole("button", { name: "下一页记录" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "下一页记录" }));
    await screen.findByText("2 / 6");
    fireEvent.click(await screen.findByText("Which train arrived?"));
    await screen.findByText("GAIA L2 · 只读历史现场");
    expect(screen.getByText("saved final answer")).toBeInTheDocument();
    expect(paths.some(path => path.includes("/events/event-2"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /3. 输入 LLM/ }));
    expect(await screen.findByText("FULL HISTORICAL INSTRUCTIONS")).toBeInTheDocument();
    expect(paths.some(path => path.includes("/events/event-2"))).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /^元信息$/ }));
    expect(screen.getByRole("region", { name: "步骤详情" })).toHaveTextContent("sensitive");
    fireEvent.click(screen.getByRole("button", { name: /^完整请求$/ }));
    expect(screen.getByText("发给模型的完整请求")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^原始事件$/ }));
    expect(screen.getByRole("region", { name: "步骤详情" })).toHaveTextContent("model.started");
    fireEvent.click(screen.getByRole("button", { name: "原始记录" }));
    expect(screen.getByRole("button", { name: "下载完整原始事件" })).toBeInTheDocument();
    expect(screen.getAllByText(/原始判分：未通过/)).toHaveLength(2);
    expect(paths.some(path => path.startsWith("/v1/runs"))).toBe(false);
    const listRequests = paths.filter(path => path.startsWith("/v1/gaia/attempts?")).length;
    fireEvent.click(screen.getByRole("button", { name: "← 返回记录列表" }));
    expect(screen.getByRole("complementary", { name: "观测记录列表" })).toBeVisible();
    expect(screen.getByRole("textbox", { name: "搜索 GAIA 记录" })).toHaveValue("train");
    expect(screen.getByText("2 / 6")).toBeVisible();
    expect(paths.filter(path => path.startsWith("/v1/gaia/attempts?")).length).toBe(listRequests);
    fireEvent.click(screen.getByRole("button", { name: "当前执行详情" }));
    expect(screen.getByRole("button", { name: "下载完整原始事件" })).toBeVisible();
  });

  it("restores deferred legacy instructions without claiming a reconstructed request is original", async () => {
    const api = new AgentApi("");
    const root = { ...event("run.started", 1, { input: "legacy question", model: "demo" }), archive_payload_deferred: true };
    const events = [root, event("model.started", 2, { model: "demo" })];
    vi.spyOn(api, "gaiaEvent").mockResolvedValue({ ...root, archive_payload_deferred: false,
      payload: { ...root.payload, instructions: "saved legacy instructions" } });
    const stage = buildExecutionPipeline(events)[0].orphanStages.find(item => item.body.kind === "llm_request")!;
    render(<GaiaStageDetail api={api} attempt="attempt-a" restricted={false} events={events} stage={stage}
      render={item => <p>{item.body.kind === "llm_request" ? item.body.instructions : "wrong stage"}</p>} />);
    expect(await screen.findByText("saved legacy instructions")).toBeInTheDocument();
    expect(screen.getByText(/此历史调用未保存完整请求快照/)).toBeInTheDocument();
  });
});
