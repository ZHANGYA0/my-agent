import { describe, expect, it } from "vitest";

import type { AgentEvent } from "./protocol";
import { pendingApproval } from "./protocol";

const base: AgentEvent = {
  id: "event-1",
  run_id: "run-1",
  conversation_id: "conversation-1",
  parent_run_id: null,
  parent_event_id: null,
  model_call_id: null,
  approval_id: "approval-1",
  artifact_id: null,
  sequence: 4,
  type: "tool.approval_required",
  sensitivity: "restricted",
  payload: {
    stage: "approval",
    risk_level: "R2",
    preview: {
      summary: "Write report.txt",
      details: { path: "report.txt" },
      diff: "+hello",
      action_digest: "a".repeat(64),
    },
  },
  occurred_at: "2026-09-14T00:00:00Z",
  schema_version: 17,
};

describe("event protocol projections", () => {
  it("derives an actionable approval without creating client-side truth", () => {
    expect(pendingApproval([base])).toMatchObject({
      runId: "run-1",
      approvalId: "approval-1",
      stage: "approval",
      riskLevel: "R2",
      preview: { summary: "Write report.txt", diff: "+hello" },
    });
  });

  it("removes the pending view after the matching append-only decision", () => {
    const decision: AgentEvent = {
      ...base,
      id: "event-2",
      sequence: 5,
      type: "tool.approved",
    };
    expect(pendingApproval([base, decision])).toBeNull();
  });
});
