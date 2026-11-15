import type {
  AgentEvent,
  ApiErrorEnvelope,
  ArtifactMetadata,
  ArtifactPreview,
  ConversationSummary,
  ConversationView,
  ObservabilitySnapshot,
  ProtocolView,
  RuntimeCapabilities,
  SearchHit,
  SourceView,
  ToolContract,
} from "./protocol";

const API_VERSION = "1";
import type { BodyPage, ExchangePage } from "./ApiExchanges";
import type { GaiaPage, GaiaDetail } from "./gaiaRecords";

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

/** Read-only client for the local observability workbench. */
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

  capabilities(): Promise<RuntimeCapabilities> {
    return this.json<RuntimeCapabilities>("/v1/capabilities");
  }

  tools(): Promise<ToolContract[]> {
    return this.json<ToolContract[]>("/v1/tools");
  }

  recentConversations(limit = 20): Promise<ConversationSummary[]> {
    return this.json<ConversationSummary[]>(`/v1/conversations/recent?limit=${limit}`);
  }

  search(query: string): Promise<SearchHit[]> {
    return this.json<SearchHit[]>(`/v1/conversations?query=${encodeURIComponent(query)}`);
  }

  conversation(conversationId: string): Promise<ConversationView> {
    return this.json<ConversationView>(`/v1/conversations/${conversationId}`);
  }

  gaiaAttempts(params: URLSearchParams): Promise<GaiaPage> {
    return this.json<GaiaPage>(`/v1/gaia/attempts?${params}`);
  }

  gaiaAttempt(id: string, restricted = false): Promise<GaiaDetail> {
    return this.json<GaiaDetail>(`/v1/gaia/attempts/${id}?include_restricted=${restricted}`);
  }

  gaiaEvent(attempt: string, event: string, restricted = false): Promise<AgentEvent> {
    return this.json<AgentEvent>(`/v1/gaia/attempts/${attempt}/events/${event}?include_restricted=${restricted}`);
  }

  gaiaSources(id: string, restricted = false): Promise<SourceView[]> {
    return this.json<SourceView[]>(`/v1/gaia/attempts/${id}/sources?include_restricted=${restricted}`);
  }

  gaiaArtifacts(id: string, restricted = false): Promise<ArtifactMetadata[]> {
    return this.json<ArtifactMetadata[]>(`/v1/gaia/attempts/${id}/artifacts?include_restricted=${restricted}`);
  }

  gaiaPreview(id: string, artifact: string, restricted = false): Promise<ArtifactPreview> {
    return this.json<ArtifactPreview>(`/v1/gaia/attempts/${id}/artifacts/${encodeURIComponent(artifact)}/preview?include_restricted=${restricted}`);
  }

  async gaiaDownload(id: string, restricted: boolean, artifact?: ArtifactMetadata): Promise<void> {
    const suffix = artifact ? `artifacts/${encodeURIComponent(artifact.artifact_id)}/content` : "events";
    const response = await this.request(`/v1/gaia/attempts/${id}/${suffix}?include_restricted=${restricted}`);
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = artifact?.filename ?? `gaia-${id}.ndjson`; anchor.click();
    URL.revokeObjectURL(url);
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

  apiExchanges(conversationId?: string, after = 0): Promise<ExchangePage> {
    const params = new URLSearchParams({ after: String(after) });
    if (conversationId) params.set("conversation_id", conversationId);
    return this.json<ExchangePage>(`/v1/api-exchanges?${params}`);
  }

  apiExchangeBody(id: string, direction: "request" | "response", offset = 0): Promise<BodyPage> {
    return this.json<BodyPage>(`/v1/api-exchanges/${encodeURIComponent(id)}/body?direction=${direction}&offset_bytes=${offset}`);
  }

  async downloadApiExchange(id: string, direction: "request" | "response"): Promise<void> {
    const response = await this.request(`/v1/api-exchanges/${encodeURIComponent(id)}/content?direction=${direction}`);
    const url = URL.createObjectURL(await response.blob());
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = `${id}-${direction}.txt`; anchor.click();
    URL.revokeObjectURL(url);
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
