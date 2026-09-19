import { describe, expect, it, vi } from "vitest";

import { AgentApi } from "./api";
import type { AgentEvent } from "./protocol";

describe("AgentApi", () => {
  it("sends version and bearer headers without persisting the token", async () => {
    const fetcher = vi.fn(async (_path: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get("Authorization")).toBe("Bearer test-token");
      expect(headers.get("X-My-Agent-API-Version")).toBe("1");
      return Response.json({
        api_version: "1",
        event_schema_version: 19,
        minimum_readable_event_schema_version: 1,
        transports: ["http", "sse", "websocket"],
        compatibility_policy: "additive",
      });
    }) as unknown as typeof fetch;
    const api = new AgentApi("test-token", fetcher);

    await expect(api.protocol()).resolves.toMatchObject({ event_schema_version: 19 });
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("decodes AgentEvent directly from SSE data frames", async () => {
    const event: AgentEvent = {
      id: "event",
      run_id: "run",
      conversation_id: "conversation",
      parent_run_id: null,
      parent_event_id: null,
      model_call_id: null,
      approval_id: null,
      artifact_id: null,
      sequence: 1,
      type: "run.started",
      sensitivity: "sensitive",
      payload: {},
      occurred_at: "2026-09-14T00:00:00Z",
      schema_version: 17,
    };
    const body = `id: event\nevent: run.started\ndata: ${JSON.stringify(event)}\n\n`;
    const fetcher = vi.fn(async () => new Response(body, { status: 200 })) as unknown as typeof fetch;
    const received: AgentEvent[] = [];

    await new AgentApi("", fetcher).streamStart("hello", (item) => received.push(item));

    expect(received).toEqual([event]);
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

  it("uploads project attachments as multipart and starts inside the selected project", async () => {
    const requested: string[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      requested.push(String(input));
      if (String(input).endsWith("/attachments")) {
        expect(init?.body).toBeInstanceOf(FormData);
        expect(new Headers(init?.headers).has("Content-Type")).toBe(false);
        return Response.json({ attachment_id: "attachment-1" });
      }
      return new Response("", { status: 200 });
    }) as unknown as typeof fetch;
    const api = new AgentApi("", fetcher);

    await api.uploadAttachment("project-1", new File(["hello"], "note.txt"));
    await api.streamStart("use the file", () => undefined, "project-1");

    expect(requested).toEqual([
      "/v1/projects/project-1/attachments",
      "/v1/projects/project-1/runs/sse",
    ]);
  });
});
