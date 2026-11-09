export type Sensitivity = "public" | "internal" | "sensitive" | "restricted";

export interface AgentEvent {
  archive_payload_deferred?: boolean;
  id: string;
  run_id: string;
  conversation_id: string | null;
  parent_run_id: string | null;
  parent_event_id: string | null;
  model_call_id: string | null;
  approval_id: string | null;
  artifact_id: string | null;
  sequence: number;
  type: string;
  sensitivity: Sensitivity;
  payload: Record<string, unknown>;
  occurred_at: string;
  schema_version: number;
}

export interface ApiErrorDetail {
  code: string;
  message: string;
  retryable: boolean;
  correlation_id: string;
}

export interface ApiErrorEnvelope {
  error: ApiErrorDetail;
  detail?: string;
}

export interface ProtocolView {
  api_version: string;
  event_schema_version: number;
  minimum_readable_event_schema_version: number;
  transports: string[];
  compatibility_policy: string;
}

export interface ToolContract {
  name: string;
  description: string;
  input_schema: unknown;
}

export interface SearchHit {
  conversation_id: string;
  run_id: string;
  event_id: string;
  role: string;
  snippet: string;
  sensitivity: Sensitivity;
}

export interface RuntimeCapabilities {
  provider: string;
  default_model: string;
  workspace: string;
}

export interface ConversationSummary {
  conversation_id: string;
  latest_run_id: string;
  status: string;
  model: string;
  workspace_path: string;
  workspace_key?: string;
  workspace_root?: string;
  message_count: number;
  preview: string;
}

export interface ConversationMessage {
  event_id: string;
  run_id: string;
  role: "user" | "assistant";
  content: string;
  occurred_at: string;
}

export interface ConversationRunProjection {
  run_id: string;
  parent_run_id: string | null;
  status: string;
  model: string;
  workspace_path: string;
  output: string | null;
  error: string | null;
}

export interface ConversationProjection {
  conversation_id: string;
  runs: ConversationRunProjection[];
  messages: ConversationMessage[];
  undone_run_ids: string[];
}

export interface ConversationView {
  conversation: ConversationProjection;
  events: AgentEvent[];
}

export interface ArtifactMetadata {
  artifact_id: string;
  sha256: string;
  total_bytes: number;
  media_type: string;
  filename: string;
  source_kind: string;
  source_call_id: string | null;
  derived_from: ArtifactLineage[];
  event_id: string;
  run_id: string;
  conversation_id: string;
  sensitivity: Sensitivity;
  created_at: string;
}

export interface ArtifactPreview {
  metadata: ArtifactMetadata;
  content: string | null;
  returned_bytes: number;
  truncated: boolean;
  binary: boolean;
  preview_kind: "text" | "pdf_text" | "binary";
}

export interface ArtifactLineage {
  path: string;
  artifact_id: string;
  sha256: string;
}

export interface ProjectAttachment {
  attachment_id: string;
  artifact_id: string;
  filename: string;
  relative_path: string;
  media_type: string;
  total_bytes: number;
  sha256: string;
  sensitivity: Sensitivity;
  created_at: string;
  removed: boolean;
}

export interface Project {
  project_id: string;
  name: string;
  instructions: string;
  workspace_path: string;
  attachments: ProjectAttachment[];
  conversation_ids: string[];
  created_at: string;
  updated_at: string;
  last_sequence: number;
}

export interface SourceView {
  source_id: string;
  url: string;
  kind: "search_result" | "page_read";
  status: "discovered" | "read" | "failed";
  tool: string;
  call_id: string;
  title: string | null;
  snippet: string | null;
  rank: number | null;
  status_code: number | null;
  failure_type: string | null;
  first_observed_at: string;
  last_observed_at: string;
  sensitivity: Sensitivity;
}

export interface SpanRecord {
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  name: string;
  started_at: string;
  ended_at: string;
  duration_ms: number;
  status: string;
  attributes: Record<string, string | boolean | number>;
}

export interface SpanLatencySummary {
  name: string;
  count: number;
  error_count: number;
  p50_ms: number;
  p95_ms: number;
}

export interface ObservabilitySnapshot {
  spans: SpanRecord[];
  latency: SpanLatencySummary[];
}

export interface ActionPreview {
  summary: string;
  details: Record<string, unknown>;
  diff: string | null;
  action_digest: string;
}

export interface PendingApproval {
  runId: string;
  approvalId: string;
  stage: string;
  riskLevel: string;
  preview: ActionPreview;
}

export interface WebSocketErrorFrame {
  type: "error";
  request_id: string;
  error: ApiErrorDetail;
  code?: string;
  message?: string;
}

export interface WebSocketEventFrame {
  type: "event";
  request_id: string;
  event: AgentEvent;
}

export type WebSocketFrame =
  | WebSocketErrorFrame
  | WebSocketEventFrame
  | { type: "operation.completed"; request_id: string };

export function conversationId(event: AgentEvent): string {
  return event.conversation_id ?? event.run_id;
}

export function pendingApproval(events: AgentEvent[]): PendingApproval | null {
  const last = [...events]
    .reverse()
    .find((event) => event.type === "tool.approval_required");
  if (!last || !last.approval_id) return null;
  const preview = last.payload.preview;
  if (!isActionPreview(preview)) return null;
  const laterDecision = events.some(
    (event) =>
      event.approval_id === last.approval_id &&
      ["tool.approved", "tool.denied"].includes(event.type),
  );
  if (laterDecision) return null;
  return {
    runId: last.run_id,
    approvalId: last.approval_id,
    stage: stringValue(last.payload.stage, "approval"),
    riskLevel: stringValue(last.payload.risk_level, "unknown"),
    preview,
  };
}

function isActionPreview(value: unknown): value is ActionPreview {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.summary === "string" &&
    typeof candidate.action_digest === "string" &&
    (candidate.diff === null || candidate.diff === undefined || typeof candidate.diff === "string")
  );
}

export function stringValue(value: unknown, fallback = "—"): string {
  return typeof value === "string" ? value : fallback;
}

export function numberValue(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}
