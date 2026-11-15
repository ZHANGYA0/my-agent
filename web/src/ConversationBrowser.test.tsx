import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ConversationBrowser } from "./ConversationBrowser";
import type { ConversationSummary } from "./protocol";

afterEach(cleanup);
it("filters sessions by text, model, directory, ID and status, and keeps selection explicit", () => {
  const select = vi.fn();
  const items: ConversationSummary[] = [
    { conversation_id: "session-1", latest_run_id: "run-1", status: "completed", model: "deepseek", workspace_path: "D:/train", message_count: 2, preview: "Train arrival" },
    { conversation_id: "session-2", latest_run_id: "run-2", status: "failed", model: "kimi", workspace_path: "D:/bank", message_count: 4, preview: "Bank savings" },
  ];
  render(<ConversationBrowser items={items} selected="session-1" onSelect={select} />);
  expect(screen.getByRole("button", { pressed: true })).toHaveTextContent("Train arrival");
  for (const query of ["Bank", "kimi", "D:/bank", "session-2"]) {
    fireEvent.change(screen.getByLabelText("筛选会话"), { target: { value: query } });
    expect(screen.queryByText("Train arrival")).not.toBeInTheDocument();
    expect(screen.getByText("Bank savings")).toBeInTheDocument();
  }
  fireEvent.click(screen.getByText("Bank savings"));
  expect(select).toHaveBeenCalledWith("session-2");
  fireEvent.change(screen.getByLabelText("会话状态"), { target: { value: "completed" } });
  expect(screen.getByText("没有符合条件的会话。")).toBeInTheDocument();
});

it("paginates the loaded conversations, supports page jumps and resets on filtering or size changes", () => {
  const items: ConversationSummary[] = Array.from({ length: 94 }, (_, i) => ({ conversation_id: `session-${i}`,
    latest_run_id: `run-${i}`, status: "completed", model: "demo", workspace_path: "D:/test",
    message_count: 2, preview: `Task ${i}` }));
  const select = vi.fn();
  render(<ConversationBrowser items={items} selected={null} onSelect={select} />);
  expect(screen.getByText("1 / 10")).toBeInTheDocument();
  expect(screen.getByText("Task 0")).toBeInTheDocument();
  expect(screen.queryByText("Task 10")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "下一页记录" }));
  expect(screen.getByText("2 / 10")).toBeInTheDocument();
  expect(screen.getByText("Task 10")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("跳转记录页码"), { target: { value: "10" } });
  fireEvent.submit(screen.getByLabelText("跳转记录页码").closest("form")!);
  expect(screen.getByText("Task 93")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "下一页记录" })).toBeDisabled();
  fireEvent.click(screen.getByText("Task 93"));
  expect(select).toHaveBeenCalledWith("session-93");
  fireEvent.change(screen.getByLabelText("每页记录数"), { target: { value: "20" } });
  expect(screen.getByText("1 / 5")).toBeInTheDocument();
  expect(screen.getByText("Task 19")).toBeInTheDocument();
  expect(screen.queryByText("Task 20")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "下一页记录" }));
  fireEvent.change(screen.getByLabelText("筛选会话"), { target: { value: "Task 93" } });
  expect(screen.getByText("1 / 1")).toBeInTheDocument();
  expect(screen.getByText("Task 93")).toBeInTheDocument();
});
