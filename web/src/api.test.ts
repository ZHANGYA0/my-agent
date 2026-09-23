import { describe, expect, it, vi } from "vitest";

import { AgentApi } from "./api";

describe("AgentApi", () => {
  it("sends version and bearer headers without persisting the token", async () => {
    const fetcher = vi.fn(async (_path: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get("Authorization")).toBe("Bearer test-token");
      expect(headers.get("X-My-Agent-API-Version")).toBe("1");
      return Response.json({
        api_version: "1",
        event_schema_version: 21,
        minimum_readable_event_schema_version: 1,
        transports: ["http", "sse", "websocket"],
        compatibility_policy: "additive",
      });
    }) as unknown as typeof fetch;
    const api = new AgentApi("test-token", fetcher);

    await expect(api.protocol()).resolves.toMatchObject({ event_schema_version: 21 });
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("loads recent conversations, timeline and observability", async () => {
    const fetcher = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.startsWith("/v1/conversations/recent")) {
        return Response.json([
          {
            conversation_id: "conversation-1",
            latest_run_id: "run-1",
            status: "completed",
            model: "demo-model",
            workspace_path: "./workspace",
            message_count: 1,
            preview: "hello",
          },
        ]);
      }
      if (path.endsWith("/timeline")) {
        return Response.json([{ id: "event-1", type: "run.started" }]);
      }
      if (path.startsWith("/v1/observability")) {
        return Response.json({ spans: [], latency: [] });
      }
      throw new Error(`Unexpected request: ${path}`);
    }) as unknown as typeof fetch;
    const api = new AgentApi("", fetcher);

    await expect(api.recentConversations()).resolves.toHaveLength(1);
    await expect(api.timeline("conversation-1")).resolves.toHaveLength(1);
    await expect(api.observability("conversation-1")).resolves.toEqual({ spans: [], latency: [] });
  });

  it("surfaces the safe correlated error model", async () => {
    const fetcher = vi.fn(async () =>
      Response.json(
        {
          error: {
            code: "authentication_required",
            message: "A valid Bearer token is required.",
            retryable: false,
            correlation_id: "correlation-1",
          },
        },
        { status: 401 },
      ),
    ) as unknown as typeof fetch;

    await expect(new AgentApi("wrong", fetcher).protocol()).rejects.toMatchObject({
      code: "authentication_required",
      correlationId: "correlation-1",
      retryable: false,
    });
  });
});
