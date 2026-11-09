import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { RecordBrowserLayout } from "./RecordBrowserLayout";

afterEach(cleanup);

it("separates navigation, filters and utilities from the searchable record content", () => {
  render(<RecordBrowserLayout title="Test records" navigation={<button>GAIA</button>}
    filters={<label>Status<select><option>completed</option></select></label>}
    utilities={<details><summary>Connection</summary>private token settings</details>}>
    <input aria-label="Search" /><table><tbody><tr><td>Full saved record</td></tr></tbody></table>
  </RecordBrowserLayout>);
  expect(screen.getByText("GAIA").closest('.record-sidebar')).not.toBeNull();
  expect(screen.getByLabelText("Status").closest('.record-sidebar')).not.toBeNull();
  expect(screen.getByText("Connection").closest('.record-sidebar')).not.toBeNull();
  expect(screen.getByLabelText("Search").closest('.record-main')).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "收起导航与筛选" }));
  expect(screen.getByLabelText("Status")).not.toBeVisible();
  expect(screen.getByText("Full saved record")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "展开导航与筛选" }));
  fireEvent.keyDown(screen.getByLabelText("Status"), { key: "Escape" });
  expect(screen.getByLabelText("Status")).not.toBeVisible();
});

it("uses controlled collapse state without remounting the main content", () => {
  const toggle = vi.fn();
  const props = { title: "Records", filters: <select aria-label="Status"><option>all</option></select>, onSidebarToggle: toggle };
  const { rerender } = render(<RecordBrowserLayout {...props} sidebarCollapsed><input aria-label="Search" /></RecordBrowserLayout>);
  fireEvent.change(screen.getByLabelText("Search"), { target: { value: "train" } });
  fireEvent.click(screen.getByRole("button", { name: "展开导航与筛选" }));
  expect(toggle).toHaveBeenCalledOnce();
  rerender(<RecordBrowserLayout {...props} sidebarCollapsed={false}><input aria-label="Search" /></RecordBrowserLayout>);
  expect(screen.getByLabelText("Search")).toHaveValue("train");
  expect(screen.getByLabelText("Status")).toBeVisible();
});
