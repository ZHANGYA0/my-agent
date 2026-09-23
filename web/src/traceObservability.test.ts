import { describe, expect, it } from "vitest";

import type { SpanRecord } from "./protocol";
import { buildSpanForest, countTraceErrors, selectKeyLatencies } from "./traceObservability";

const runSpan: SpanRecord = {
  trace_id: "t1",
  span_id: "run",
  parent_span_id: null,
  name: "agent.run",
  started_at: "2026-09-14T00:00:00.000Z",
  ended_at: "2026-09-14T00:00:04.000Z",
  duration_ms: 4000,
  status: "ok",
  attributes: { "agent.run.id": "run-1" },
};

const modelSpan: SpanRecord = {
  ...runSpan,
  span_id: "model",
  parent_span_id: "run",
  name: "agent.model.generate",
  started_at: "2026-09-14T00:00:01.000Z",
  ended_at: "2026-09-14T00:00:03.000Z",
  duration_ms: 2000,
};

describe("buildSpanForest", () => {
  it("nests spans by parent_span_id", () => {
    const forest = buildSpanForest([runSpan, modelSpan]);
    expect(forest).toHaveLength(1);
    expect(forest[0]?.span.span_id).toBe("run");
    expect(forest[0]?.children[0]?.span.span_id).toBe("model");
    expect(forest[0]?.children[0]?.depth).toBe(1);
    expect(forest[0]?.children[0]?.offsetMs).toBe(1000);
  });
});

describe("trace summaries", () => {
  it("counts error spans", () => {
    expect(countTraceErrors([runSpan, { ...modelSpan, status: "error" }])).toBe(1);
  });

  it("prefers key span latency rows", () => {
    const rows = selectKeyLatencies([
      { name: "agent.run", count: 1, error_count: 0, p50_ms: 10, p95_ms: 12 },
      { name: "agent.api.request", count: 5, error_count: 0, p50_ms: 1, p95_ms: 2 },
      { name: "agent.model.generate", count: 1, error_count: 0, p50_ms: 20, p95_ms: 22 },
    ]);
    expect(rows.map((row) => row.name)).toEqual(["agent.run", "agent.model.generate"]);
  });
});
