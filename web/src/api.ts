import type {
  AgentEvent,
  ApiErrorEnvelope,
  ArtifactMetadata,
  ArtifactPreview,
  ObservabilitySnapshot,
  Project,
  ProjectAttachment,
  ProtocolView,
  SearchHit,
  SourceView,
} from "./protocol";

const API_VERSION = "1";

export class ApiFailure extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly correlationId: string | null;

  constructor(message: string, code = "client_error", retryable = false, correlationId?: string) {
    super(message);
    this.name = "ApiFailure";
    this.code = code;
    this.retryable = retryable;
    this.correlationId = correlationId ?? null;
  }
}

export class AgentApi {
  private readonly fetcher: typeof fetch;

  constructor(
    private readonly token: string,
    fetcher?: typeof fetch,
  ) {
    this.fetcher = fetcher ?? window.fetch.bind(window);
  }

  protocol(): Promise<ProtocolView> {
    return this.json<ProtocolView>("/v1/protocol");
  }

  projects(): Promise<Project[]> {
    return this.json<Project[]>("/v1/projects");
  }

  createProject(name: string, instructions: string): Promise<Project> {
    return this.json<Project>("/v1/projects", {
      method: "POST",
      body: JSON.stringify({ name, instructions }),
    });
  }

  updateProject(projectId: string, instructions: string): Promise<Project> {
    return this.json<Project>(`/v1/projects/${projectId}`, {
      method: "PATCH",
      body: JSON.stringify({ instructions }),
    });
  }

  uploadAttachment(projectId: string, file: File): Promise<ProjectAttachment> {
    const body = new FormData();
    body.append("file", file);
    return this.json<ProjectAttachment>(`/v1/projects/${projectId}/attachments`, {
      method: "POST",
      body,
    });
  }

  removeAttachment(projectId: string, attachmentId: string): Promise<Project> {
    return this.json<Project>(`/v1/projects/${projectId}/attachments/${attachmentId}`, {
      method: "DELETE",
    });
  }

  async downloadAttachment(projectId: string, attachment: ProjectAttachment): Promise<void> {
    const response = await this.request(
      `/v1/projects/${projectId}/attachments/${attachment.attachment_id}/content`,
    );
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = attachment.filename;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  search(query: string): Promise<SearchHit[]> {
    return this.json<SearchHit[]>(`/v1/conversations?query=${encodeURIComponent(query)}`);
  }

  timeline(conversationId: string, includeRestricted = false): Promise<AgentEvent[]> {
    const suffix = includeRestricted ? "?include_restricted=true" : "";
    return this.json<AgentEvent[]>(`/v1/conversations/${conversationId}/timeline${suffix}`);
  }

  observability(conversationId?: string): Promise<ObservabilitySnapshot> {
    const query = conversationId
      ? `?conversation_id=${encodeURIComponent(conversationId)}`
      : "";
    return this.json<ObservabilitySnapshot>(`/v1/observability${query}`);
  }

  artifacts(conversationId: string): Promise<ArtifactMetadata[]> {
    return this.json<ArtifactMetadata[]>(`/v1/conversations/${conversationId}/artifacts`);
  }

  sources(conversationId: string, includeRestricted = false): Promise<SourceView[]> {
    const suffix = includeRestricted ? "?include_restricted=true" : "";
    return this.json<SourceView[]>(`/v1/conversations/${conversationId}/sources${suffix}`);
  }

  preview(conversationId: string, artifactId: string): Promise<ArtifactPreview> {
    return this.json<ArtifactPreview>(
      `/v1/conversations/${conversationId}/artifacts/${encodeURIComponent(artifactId)}/preview`,
    );
  }

  async download(conversationId: string, artifact: ArtifactMetadata): Promise<void> {
    const response = await this.request(
      `/v1/conversations/${conversationId}/artifacts/${encodeURIComponent(artifact.artifact_id)}/content`,
    );
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = artifact.filename;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  streamStart(
    input: string,
    onEvent: (event: AgentEvent) => void,
    projectId?: string,
  ): Promise<void> {
    const path = projectId ? `/v1/projects/${projectId}/runs/sse` : "/v1/runs/sse";
    return this.stream(path, { input }, onEvent);
  }

  streamFollowUp(
    conversationId: string,
    input: string,
    onEvent: (event: AgentEvent) => void,
  ): Promise<void> {
    return this.stream(
      `/v1/conversations/${conversationId}/messages/sse`,
      { input },
      onEvent,
    );
  }

  async resume(runId: string, decision: "approve" | "deny", digest: string): Promise<AgentEvent[]> {
    const view = await this.json<{ events: AgentEvent[] }>(`/v1/runs/${runId}/resume`, {
      method: "POST",
      body: JSON.stringify({ decision, action_digest: digest, scope: "once" }),
    });
    return view.events;
  }

  async cancel(runId: string): Promise<AgentEvent[]> {
    const view = await this.json<{ events: AgentEvent[] }>(`/v1/runs/${runId}/cancel`, {
      method: "POST",
    });
    return view.events;
  }

  async steer(runId: string, input: string): Promise<AgentEvent> {
    return this.json<AgentEvent>(`/v1/runs/${runId}/steer`, {
      method: "POST",
      body: JSON.stringify({ input }),
    });
  }

  private async stream(
    path: string,
    body: Record<string, unknown>,
    onEvent: (event: AgentEvent) => void,
  ): Promise<void> {
    const response = await this.request(path, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!response.body) throw new ApiFailure("浏览器没有提供流式响应。", "stream_unavailable");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done }).replaceAll("\r\n", "\n");
      const frames = buffer.split("\n\n");
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        const data = frame
          .split("\n")
          .find((line) => line.startsWith("data: "))
          ?.slice(6);
        if (data) onEvent(JSON.parse(data) as AgentEvent);
      }
      if (done) break;
    }
  }

  private async json<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await this.request(path, init);
    return (await response.json()) as T;
  }

  private async request(path: string, init: RequestInit = {}): Promise<Response> {
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    headers.set("X-My-Agent-API-Version", API_VERSION);
    if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    const response = await this.fetcher(path, { ...init, headers });
    if (!response.ok) {
      let error: ApiErrorEnvelope | null = null;
      try {
        error = (await response.json()) as ApiErrorEnvelope;
      } catch {
        // Non-JSON proxy errors intentionally collapse to a safe client message.
      }
      throw new ApiFailure(
        error?.error.message ?? `请求失败 (${response.status})。`,
        error?.error.code ?? "http_error",
        error?.error.retryable ?? response.status >= 500,
        error?.error.correlation_id,
      );
    }
    return response;
  }
}
