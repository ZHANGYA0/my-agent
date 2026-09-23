import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { formatRawJson, JsonView, tryParseJson, ValueView } from "./JsonView";

afterEach(() => cleanup());

describe("tryParseJson", () => {
  it("parses object and array strings", () => {
    expect(tryParseJson('{"exit_code": 0}')).toEqual({ exit_code: 0 });
    expect(tryParseJson("[1, 2]")).toEqual([1, 2]);
  });

  it("leaves plain text alone", () => {
    expect(tryParseJson("hello")).toBeUndefined();
    expect(tryParseJson("{broken")).toBeUndefined();
  });
});

describe("JsonView", () => {
  it("renders object keys instead of a raw string dump", () => {
    render(<JsonView value={{ provider: "deepseek", item_count: 1 }} />);
    expect(screen.getByText("provider")).toBeInTheDocument();
    expect(screen.getByText('"deepseek"')).toBeInTheDocument();
    expect(screen.getByText("item_count")).toBeInTheDocument();
    expect(screen.getByText("1")).toBeInTheDocument();
  });

  it("parses nested JSON strings", () => {
    render(<JsonView value={{ output: '{"stdout":"ok","exit_code":0}' }} />);
    expect(screen.getByText("parsed json")).toBeInTheDocument();
    expect(screen.getByText("stdout")).toBeInTheDocument();
    expect(screen.getByText("exit_code")).toBeInTheDocument();
  });

  it("copies pretty-printed JSON", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<JsonView value={{ provider: "deepseek", item_count: 1 }} />);
    fireEvent.click(screen.getByRole("button", { name: "复制 JSON" }));
    expect(await screen.findByRole("button", { name: "已复制" })).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith(formatRawJson({ provider: "deepseek", item_count: 1 }));
  });
});

describe("ValueView", () => {
  it("keeps prose as text and parses JSON strings", () => {
    const { rerender } = render(<ValueView value="plain instruction" />);
    expect(screen.getByText("plain instruction")).toBeInTheDocument();
    rerender(<ValueView value='{"name":"echo"}' />);
    expect(screen.getByText("name")).toBeInTheDocument();
    expect(screen.getByText('"echo"')).toBeInTheDocument();
  });
});
