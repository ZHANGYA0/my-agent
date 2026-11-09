import type { AgentEvent } from "./protocol";

export interface GaiaAttempt {
  attempt_id: string;
  task_id: string;
  level: number | null;
  batch: string;
  batch_id: string;
  conversation_id: string;
  run_id: string;
  question: string;
  model: string;
  provider: string;
  started_at: string;
  updated_at: string;
  status: string;
  original_score: boolean | null;
  event_count: number;
  run_count: number;
  database?: string;
}

export interface GaiaPage {
  items: GaiaAttempt[];
  total: number;
  offset: number;
  has_more: boolean;
  batches: [string, string][];
  issues: { source: string; error_type: string }[];
}

export interface GaiaDetail {
  attempt: GaiaAttempt;
  manifest: Record<string, unknown>;
  result: Record<string, unknown>;
  events: AgentEvent[];
  deferred_count: number;
  warnings: string[];
}
