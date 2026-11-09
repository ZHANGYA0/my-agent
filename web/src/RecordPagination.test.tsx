import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { recordAvailableHeight, recordPageCapacity, RecordPagination, useRecordPagination } from "./RecordPagination";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("calculates a bounded page size from actual table space", () => {
  expect(recordPageCapacity(510, 34, 44)).toBe(10);
  expect(recordPageCapacity(730, 34, 44)).toBe(15);
  expect(recordPageCapacity(120, 34, 52)).toBe(1);
  expect(recordPageCapacity(10000, 34, 44)).toBe(100);
  expect(recordPageCapacity(0, 34, 44)).toBe(10);
  expect(recordAvailableHeight(700, 150, 60)).toBe(490);
  expect(recordAvailableHeight(200, 150, 100)).toBe(1);
});

it("sizes from available space so a short last page does not shrink the page size", () => {
  let listHeight = 442;
  let viewportBottom = 700;
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("workbench") ? 600 : listHeight;
  });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const [top, height] = this.classList.contains("workbench") ? [100, viewportBottom - 100]
      : this.classList.contains("list") ? [150, listHeight]
      : this.tagName === "THEAD" ? [150, 20]
      : this.tagName === "NAV" ? [0, 40] : this.classList.contains("record-utilities") ? [0, 20] : [0, 0];
    return { top, bottom: top + height, height, left: 0, right: 500, width: 500, x: 0, y: top, toJSON() {} };
  });
  function Harness() {
    const p = useRecordPagination(94);
    return <main className="workbench"><aside className="records-page"><div>
      <div className="list" ref={p.listRef} style={p.listStyle}><table><thead><tr><th>Task</th></tr></thead></table></div><nav />
      <output>{p.page + 1} / {p.limit}</output><button onClick={() => p.setPage(3)}>Choose page</button>
    </div><div className="record-utilities" /></aside></main>;
  }
  render(<Harness />);
  fireEvent.click(screen.getByText("Choose page"));
  expect(screen.getByText("4 / 10")).toBeInTheDocument();
  expect(document.querySelector('.list')).toHaveStyle({ maxHeight: "490px" });
  listHeight = 72; fireEvent(window, new Event("resize"));
  expect(screen.getByText("4 / 10")).toBeInTheDocument();
  expect(document.querySelector('.list')).toHaveStyle({ maxHeight: "490px" });
  viewportBottom = 160; fireEvent(window, new Event("resize"));
  expect(screen.getByText("1 / 1")).toBeInTheDocument();
  expect(document.querySelector('.list')).toHaveStyle({ maxHeight: "66px" });
});

it("does not reset the page when the list is temporarily hidden", () => {
  let height = 442;
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => height);
  function Harness() {
    const p = useRecordPagination(94);
    return <><div ref={p.listRef} /><output>{p.page + 1} / {p.limit}</output>
      <button onClick={() => p.setPage(3)}>Choose page</button></>;
  }
  render(<Harness />);
  fireEvent.click(screen.getByText("Choose page"));
  expect(screen.getByText("4 / 10")).toBeInTheDocument();
  height = 0; fireEvent(window, new Event("resize"));
  expect(screen.getByText("4 / 10")).toBeInTheDocument();
  height = 662; fireEvent(window, new Event("resize"));
  expect(screen.getByText("1 / 15")).toBeInTheDocument();
});

it("validates jumps and disables navigation while loading", () => {
  const page = vi.fn();
  const props = { total: 94, page: 0, limit: 10, requested: "auto", onPage: page, onSize: vi.fn() };
  const { rerender } = render(<RecordPagination {...props} />);
  expect(screen.getByRole("button", { name: "上一页记录" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("跳转记录页码"), { target: { value: "11" } });
  fireEvent.submit(screen.getByLabelText("跳转记录页码").closest("form")!);
  expect(page).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("跳转记录页码"), { target: { value: "10" } });
  fireEvent.submit(screen.getByLabelText("跳转记录页码").closest("form")!);
  expect(page).toHaveBeenCalledWith(9);
  rerender(<RecordPagination {...props} loading />);
  expect(screen.getByRole("button", { name: "下一页记录" })).toBeDisabled();
  expect(screen.getByLabelText("每页记录数")).toBeDisabled();
});
