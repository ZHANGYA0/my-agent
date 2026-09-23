import type { SpanLatencySummary, SpanRecord } from "./protocol";

export interface SpanTreeNode {
  span: SpanRecord;
  children: SpanTreeNode[];
  depth: number;
  offsetMs: number;
}

const KEY_SPAN_NAMES = [
  "agent.run",
  "agent.turn",
  "agent.model.generate",
  "agent.tool.execute",
  "agent.sandbox.execute",
];

export function buildSpanForest(spans: SpanRecord[]): SpanTreeNode[] {
  if (spans.length === 0) return [];
  const byParent = new Map<string | null, SpanRecord[]>();
  for (const span of spans) {
    const parent = span.parent_span_id;
    const bucket = byParent.get(parent);
    if (bucket) bucket.push(span);
    else byParent.set(parent, [span]);
  }
  for (const bucket of byParent.values()) {
    bucket.sort((left, right) => Date.parse(left.started_at) - Date.parse(right.started_at));
  }
  const originMs = Math.min(...spans.map((span) => Date.parse(span.started_at)));
  const roots = byParent.get(null) ?? [];
  const walk = (span: SpanRecord, depth: number): SpanTreeNode => ({
    span,
    depth,
    offsetMs: Math.max(0, Date.parse(span.started_at) - originMs),
    children: (byParent.get(span.span_id) ?? []).map((child) => walk(child, depth + 1)),
  });
  return roots.map((span) => walk(span, 0));
}

export function countTraceErrors(spans: SpanRecord[]): number {
  return spans.filter((span) => span.status === "error").length;
}

export function selectKeyLatencies(latency: SpanLatencySummary[]): SpanLatencySummary[] {
  const byName = new Map(latency.map((item) => [item.name, item]));
  const selected = KEY_SPAN_NAMES.map((name) => byName.get(name)).filter(
    (item): item is SpanLatencySummary => item !== undefined,
  );
  if (selected.length > 0) return selected;
  return latency.slice(0, 6);
}

export function formatAttributeValue(value: string | boolean | number): string {
  if (typeof value === "boolean") return value ? "true" : "false";
  return String(value);
}
