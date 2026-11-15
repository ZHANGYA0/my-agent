import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AgentApi } from "./api";
import { ApiExchanges } from "./ApiExchanges";

describe("actual API exchange evidence", () => {
  afterEach(cleanup);
  it("renders failed attempts, raw bodies, continuation, and global evaluation scope", async () => {
    const paths: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input); paths.push(path);
      if (path.startsWith("/v1/api-exchanges?")) return Response.json({
        items: [{ id: "attempt-1", position: 1, provider: "deepseek", purpose: "model",
          started_at: "2026-10-17T00:00:00Z", method: "POST", url: "https://model.test/responses",
          state: "cancelled", status_code: 200, elapsed_seconds: 120, gateway_attempt: 1,
          request_bytes: 18, response_bytes: 100, response_complete: false, capture_error: null }],
        has_more: false, next_after: null, capture_errors_in_process: 0,
      });
      if (path.includes("/body?")) return Response.json({
        content: path.includes("offset_bytes=18") ? "remaining raw bytes" : '<html>literal, not executed</html>',
        content_base64: "YWJj", offset_bytes: path.includes("offset_bytes=18") ? 18 : 0,
        returned_bytes: 18, total_bytes: 100,
        has_more: !path.includes("offset_bytes=18"), next_offset_bytes: 18,
        chunks: [{ sequence: 0, received_at: "2026-10-17T00:00:01Z", offset_bytes: 0, bytes: 18 }],
      });
      throw new Error(`Unexpected path ${path}`);
    });
    const api = new AgentApi("local-token", fetcher as typeof fetch);
    render(<ApiExchanges api={api} conversation="conversation" />);
    fireEvent.click(screen.getByText("加载 / 刷新 API 记录"));
    expect(await screen.findByText(/网关尝试 1/)).toBeInTheDocument();
    expect(screen.getByText(/响应未完整收到或记录异常/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("查看返回内容（100 B）"));
    expect(await screen.findByText('<html>literal, not executed</html>')).toBeInTheDocument();
    fireEvent.click(screen.getByText("读取下一段正文"));
    expect(await screen.findByText("remaining raw bytes")).toBeInTheDocument();
    expect(paths.some(path => path.includes("direction=response&offset_bytes=18"))).toBe(true);
    // Narrow screens switch panes instead of squeezing a body under the list.
    expect(document.querySelector('.api-exchange-layout')).toHaveClass("show-api-body");
    fireEvent.click(screen.getByRole("button", { name: "← API 请求列表" }));
    expect(document.querySelector('.api-exchange-layout')).not.toHaveClass("show-api-body");
    expect(screen.getByText("remaining raw bytes")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByText("加载 / 刷新 API 记录"));
    await waitFor(() => expect(paths.at(-1)).toBe("/v1/api-exchanges?after=0"));
  });

  it("shows capture failures instead of claiming complete observation", async () => {
    const api = new AgentApi("", vi.fn(async () => Response.json({
      items: [], has_more: false, next_after: null, capture_errors_in_process: 1,
      last_capture_error_type: "OperationalError",
    })) as typeof fetch);
    render(<ApiExchanges api={api} conversation={null} />);
    fireEvent.click(screen.getByText("加载 / 刷新 API 记录"));
    expect(await screen.findByRole("alert")).toHaveTextContent("OperationalError");
  });

  it("ignores a late body response after changing conversations", async () => {
    let finish: (value: { content: string }) => void = () => {};
    const api = new AgentApi("");
    vi.spyOn(api, "apiExchanges").mockResolvedValue({
      items: [{ id: "old-attempt", position: 1, provider: "demo", method: "POST", url: "https://model.test",
        started_at: "2026-10-18T00:00:00Z", state: "completed", status_code: 200, elapsed_seconds: 1,
        request_bytes: 10, response_bytes: 20, response_complete: true, capture_error: null }],
      has_more: false, next_after: null, capture_errors_in_process: 0, last_capture_error_type: null,
    });
    vi.spyOn(api, "apiExchangeBody").mockImplementation(() => new Promise(resolve => {
      finish = value => resolve({ ...value, content_base64: "", offset_bytes: 0, returned_bytes: 1,
        total_bytes: 1, next_offset_bytes: null, has_more: false, chunks: [] });
    }));
    const { rerender } = render(<ApiExchanges api={api} conversation="old-conversation" />);
    fireEvent.click(screen.getByText("加载 / 刷新 API 记录"));
    fireEvent.click(await screen.findByText("查看返回内容（20 B）"));
    rerender(<ApiExchanges api={api} conversation="new-conversation" />);
    await act(async () => { finish({ content: "old conversation body must not reappear" }); });
    await waitFor(() => expect(screen.queryByText("old conversation body must not reappear")).not.toBeInTheDocument());
    expect(screen.queryByText("实际返回正文")).not.toBeInTheDocument();
  });
});
