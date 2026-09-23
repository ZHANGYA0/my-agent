import { FormEvent, useEffect, useMemo, useState } from "react";

import { AgentApi, ApiFailure } from "./api";
import type {
  AgentEvent,
  ArtifactMetadata,
  ArtifactPreview,
  ConversationProjection,
  ConversationSummary,
  ObservabilitySnapshot,
  ProtocolView,
  SearchHit,
  SourceView,
} from "./protocol";
import { numberValue, stringValue } from "./protocol";
import {
  buildConversationTurns,
  buildSessionOverview,
  formatTurnCost,
  formatTurnDuration,
  formatUsageLine,
  type ConversationTurn,
  type SessionOverview,
  type TranscriptStep,
} from "./conversationTurns";
import {
  buildExecutionPipeline,
  countPipelineStages,
  llmRequestItemLabel,
  llmRequestSnapshot,
  type LlmRequestTool,
  type PipelineBody,
  type PipelineStage,
  type RunPipeline,
} from "./executionPipeline";
import { JsonView, ValueView } from "./JsonView";
import {
  buildSpanForest,
  countTraceErrors,
  formatAttributeValue,
  selectKeyLatencies,
  type SpanTreeNode,
} from "./traceObservability";

function App() {
  const [token, setToken] = useState("");
  const api = useMemo(() => new AgentApi(token), [token]);
  const [protocol, setProtocol] = useState<ProtocolView | null>(null);
  const [conversation, setConversation] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [projection, setProjection] = useState<ConversationProjection | null>(null);
  const [artifacts, setArtifacts] = useState<ArtifactMetadata[]>([]);
  const [sources, setSources] = useState<SourceView[]>([]);
  const [selectedArtifact, setSelectedArtifact] = useState<ArtifactPreview | null>(null);
  const [traceSnapshot, setTraceSnapshot] = useState<ObservabilitySnapshot | null>(null);
  const [query, setQuery] = useState("");
  const [conversationInput, setConversationInput] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [recent, setRecent] = useState<ConversationSummary[]>([]);
  const [includeRestricted, setIncludeRestricted] = useState(false);
  const [notice, setNotice] = useState("正在读取系统数据库中的会话。");
  const [toolContracts, setToolContracts] = useState<LlmRequestTool[]>([]);

  const turns = buildConversationTurns(events, projection);
  const sessionOverview = buildSessionOverview(events, projection);
  const pipelines = buildExecutionPipeline(events, toolContracts);
  const pipelineStageCount = pipelines.reduce((sum, run) => sum + countPipelineStages(run), 0);
  const gitChanges = latestGitChanges(events);
  const stats = summarize(events, pipelines.length, pipelineStageCount, sessionOverview);
  const latencyRows = selectKeyLatencies(traceSnapshot?.latency ?? []);
  const traceErrors = countTraceErrors(traceSnapshot?.spans ?? []);
  const traceForest = buildSpanForest(traceSnapshot?.spans ?? []);

  async function connect() {
    await perform(async () => {
      const discovered = await api.protocol();
      setProtocol(discovered);
      try {
        const specs = await api.tools();
        setToolContracts(specs);
      } catch {
        setToolContracts([]);
      }
      await refreshRecent();
      setNotice(`API v${discovered.api_version} · Event v${discovered.event_schema_version}`);
    });
  }

  useEffect(() => {
    void connect();
  }, [api]);

  async function refreshRecent() {
    const summaries = await api.recentConversations(100);
    setRecent(summaries);
    if (summaries.length === 0) {
      setNotice("系统数据库里还没有会话。在任意目录运行 my-agent tui 后会出现在这里。");
    }
  }

  async function loadConversation(id: string) {
    await perform(async () => {
      const view = await api.conversation(id);
      const timeline = await api.timeline(id, includeRestricted);
      setConversation(id);
      setConversationInput(id);
      setProjection(view.conversation);
      setEvents(timeline.length > 0 ? timeline : view.events);
      setRunId(view.conversation.runs.at(-1)?.run_id ?? timeline.at(-1)?.run_id ?? null);
      setSelectedArtifact(null);
      await Promise.all([refreshArtifacts(id), refreshSources(id), refreshObservability(id)]);
      setNotice(`已加载 ${timeline.length} 条 AgentEvent，按执行链路结构化展示。`);
    });
  }

  async function refreshArtifacts(id = conversation) {
    if (!id) return;
    setArtifacts(await api.artifacts(id));
  }

  async function refreshSources(id = conversation) {
    if (!id) return;
    setSources(await api.sources(id, includeRestricted));
  }

  async function refreshObservability(id = conversation) {
    setTraceSnapshot(await api.observability(id ?? undefined));
  }

  async function refreshConversation() {
    if (!conversation) return;
    await loadConversation(conversation);
  }

  async function search(event: FormEvent) {
    event.preventDefault();
    if (!query.trim()) return;
    await perform(async () => {
      setHits(await api.search(query.trim()));
      setNotice("搜索结果来自可丢弃的消息投影。");
    });
  }

  async function loadConversationById(event: FormEvent) {
    event.preventDefault();
    const id = conversationInput.trim();
    if (!id) return;
    await loadConversation(id);
  }

  async function inspectArtifact(artifact: ArtifactMetadata) {
    if (!conversation) return;
    await perform(async () => setSelectedArtifact(await api.preview(conversation, artifact.artifact_id)));
  }

  async function perform(action: () => Promise<void>) {
    try {
      await action();
    } catch (error) {
      showError(error);
    }
  }

  function showError(error: unknown) {
    if (error instanceof ApiFailure) {
      const reference = error.correlationId ? ` · 定位 ${error.correlationId}` : "";
      setNotice(`${error.message}${reference}`);
    } else if (error instanceof Error) {
      setNotice(`客户端操作失败 (${error.name})：${error.message}`);
    } else setNotice("操作失败，请查看 Runtime 事件和服务日志。");
  }

  return (
    <div className="shell">
      <header className="topbar">
        <div>
          <span className="eyebrow">MY AGENT / OBSERVABILITY</span>
          <h1>可观测工作台</h1>
        </div>
        <div className={`connection ${protocol ? "online" : ""}`}>
          <span /> {protocol ? `API ${protocol.api_version} · Event ${protocol.event_schema_version}` : "正在读取"}
        </div>
      </header>

      <main className="layout">
        <aside className="sidebar panel">
          <section>
            <label htmlFor="token">访问令牌</label>
            <input
              id="token"
              type="password"
              autoComplete="off"
              value={token}
              onChange={(event) => setToken(event.target.value)}
              placeholder="本机可留空"
            />
            <p className="hint">页面打开后直接读取本机服务。只有配置了访问令牌时才填写，令牌只留在当前页面内存。</p>
          </section>

          <section>
            <div className="section-heading">
              <label htmlFor="recent">全部会话</label>
              <button type="button" className="ghost" onClick={() => perform(refreshRecent)} disabled={!protocol}>
                刷新
              </button>
            </div>
            <p className="hint">系统数据库中的全部会话，每条标出所属目录。</p>
            <div className="search-results" id="recent">
              {!protocol && <p className="hint">正在读取会话。</p>}
              {protocol && recent.length === 0 && (
                <p className="hint">系统数据库里还没有会话。在任意目录运行 <code>my-agent tui</code> 后会出现在这里。</p>
              )}
              {recent.map((item) => (
                <button
                  key={item.conversation_id}
                  className={`search-hit ${conversation === item.conversation_id ? "selected" : ""}`}
                  onClick={() => loadConversation(item.conversation_id)}
                >
                  <strong>{conversationLocation(item)}</strong>
                  <span>{item.preview || item.conversation_id.slice(0, 8)}</span>
                  <small>{item.status} · {item.model} · {item.message_count} 条消息</small>
                </button>
              ))}
            </div>
          </section>

          <section>
            <label htmlFor="conversation-id">会话 ID</label>
            <form className="row" onSubmit={loadConversationById}>
              <input
                id="conversation-id"
                value={conversationInput}
                onChange={(event) => setConversationInput(event.target.value)}
                placeholder="conversation-uuid"
              />
              <button type="submit" className="secondary">加载</button>
            </form>
          </section>

          <section>
            <label htmlFor="search">按内容搜索</label>
            <form className="row" onSubmit={search}>
              <input id="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="消息关键词" />
              <button type="submit" className="secondary">搜索</button>
            </form>
            <div className="search-results">
              {hits.map((hit) => (
                <button key={hit.event_id} className="search-hit" onClick={() => loadConversation(hit.conversation_id)}>
                  <strong>{hit.role === "user" ? "你" : "Agent"}</strong>
                  <span>{hit.snippet}</span>
                </button>
              ))}
            </div>
          </section>

          <section className="identity">
            <span>Conversation</span>
            <code>{conversation ?? "—"}</code>
            <span>Latest run</span>
            <code>{runId ?? "—"}</code>
            <label className="restricted-toggle">
              <input
                type="checkbox"
                checked={includeRestricted}
                onChange={(event) => setIncludeRestricted(event.target.checked)}
              />
              刷新时显示 restricted 事件
            </label>
          </section>
        </aside>

        <section className="workspace">
          <div className="metrics">
            <Metric label="状态" value={stats.status} />
            <Metric label="Run" value={String(pipelines.length)} />
            <Metric label="链路阶段" value={String(pipelineStageCount)} />
            <Metric label="Token" value={String(stats.tokens)} />
            <Metric label="估算成本" value={`$${stats.cost.toFixed(6)}`} />
            <Metric label="会话延迟" value={stats.duration} />
            <Metric label="Trace 错误" value={String(traceErrors)} />
          </div>

          {latencyRows.length > 0 && (
            <section className="latency panel" aria-label="阶段延迟">
              <div className="section-title">
                <div><span className="eyebrow">LOCAL OTEL</span><h2>阶段延迟</h2></div>
              </div>
              <div className="latency-table">
                <div className="latency-row latency-head">
                  <span>Span</span>
                  <span>次数</span>
                  <span>错误</span>
                  <span>P50</span>
                  <span>P95</span>
                </div>
                {latencyRows.map((row) => (
                  <div className="latency-row" key={row.name}>
                    <span>{row.name}</span>
                    <span>{row.count}</span>
                    <span>{row.error_count}</span>
                    <span>{formatLatency(row.p50_ms)}</span>
                    <span>{formatLatency(row.p95_ms)}</span>
                  </div>
                ))}
              </div>
            </section>
          )}

          <section className="pipeline panel" aria-label="执行链路">
            <div className="section-title">
              <div><span className="eyebrow">EXECUTION TRACE</span><h2>执行链路</h2></div>
              {conversation && <button className="ghost" onClick={refreshConversation}>从事实源刷新</button>}
            </div>
            <p className="hint pipeline-hint">
              按 AgentEvent 事实重建：用户输入 → 上下文组装 → 发给 LLM 的指令/消息/工具 → LLM 响应 → 工具调用/结果。每个阶段展示完整 payload，而非 TUI 摘要。
            </p>
            {sessionOverview && <SessionHeader overview={sessionOverview} />}
            <div className="pipeline-list">
              {pipelines.length === 0 && (
                <div className="empty">选择会话后，完整执行链路会按 Run / Turn 出现在这里。</div>
              )}
              {pipelines.map((run) => <RunPipelineCard key={run.runId} run={run} />)}
            </div>
            {turns.length > 0 && (
              <details className="raw-events">
                <summary>对话摘要（{turns.length} 轮）</summary>
                <div className="turn-list compact">
                  {turns.map((turn) => <TurnCard key={turn.runId} turn={turn} />)}
                </div>
              </details>
            )}
            {events.length > 0 && (
              <details className="raw-events">
                <summary>原始事件流（{events.length}）</summary>
                <div className="event-list compact">
                  {events.map((event) => <EventCard key={event.id} event={event} />)}
                </div>
              </details>
            )}
          </section>

          <section className="traces panel" aria-label="Trace 时间线">
            <div className="section-title">
              <div><span className="eyebrow">REDACTED OTEL</span><h2>Trace 树</h2></div>
              <button className="ghost" onClick={() => perform(refreshObservability)} disabled={!conversation}>
                刷新 Trace
              </button>
            </div>
            <div className="trace-tree">
              {!traceForest.length && <div className="empty">加载会话后，安全 Span 会出现在这里。</div>}
              {traceForest.map((node) => (
                <TraceTreeNodeView key={node.span.span_id} node={node} />
              ))}
            </div>
          </section>

          {gitChanges && (
            <section className="changes panel" aria-label="代码变更">
              <div className="section-title">
                <div><span className="eyebrow">GIT / READ ONLY</span><h2>代码变更</h2></div>
              </div>
              <p className="hint">{gitChanges.status.length} 个工作区变更</p>
              <pre className="diff">{gitChanges.diff || "当前没有文本差异。"}</pre>
              {gitChanges.truncated && <p className="hint">差异过长，当前只显示有界预览。</p>}
            </section>
          )}

          <footer className="status panel">
            <p>{notice}</p>
          </footer>
        </section>

        <aside className="artifacts panel">
          <div className="section-title">
            <div><span className="eyebrow">TRACEABLE WEB</span><h2>来源</h2></div>
          </div>
          {sources.length === 0 && <div className="empty">当前会话还没有外部来源。</div>}
          {sources.map((source) => (
            <article className={`source source-${source.status}`} key={source.source_id}>
              <a href={source.url} target="_blank" rel="noreferrer">
                {source.title ?? source.url}
              </a>
              <span>{source.status} · {source.tool}{source.status_code ? ` · HTTP ${source.status_code}` : ""}</span>
              {source.snippet && <p>{source.snippet}</p>}
              {source.failure_type && <p className="source-error">读取失败：{source.failure_type}</p>}
            </article>
          ))}
          <div className="artifact-divider" />
          <div className="section-title"><div><span className="eyebrow">CONTENT-ADDRESSED</span><h2>Artifacts</h2></div></div>
          {artifacts.length === 0 && <div className="empty">当前会话还没有产物。</div>}
          {artifacts.map((artifact) => (
            <article className="artifact" key={`${artifact.event_id}-${artifact.artifact_id}`}>
              <strong>{artifact.filename}</strong>
              <span>{artifact.media_type} · {formatBytes(artifact.total_bytes)}</span>
              <code>{artifact.artifact_id.slice(0, 22)}…</code>
              <div className="row">
                <button className="secondary" onClick={() => inspectArtifact(artifact)}>预览</button>
                <button className="ghost" onClick={() => perform(async () => {
                  if (conversation) await api.download(conversation, artifact);
                })}>下载</button>
              </div>
            </article>
          ))}
          {selectedArtifact && (
            <section className="preview">
              <div className="section-title"><strong>{selectedArtifact.metadata.filename}</strong><button className="ghost" onClick={() => setSelectedArtifact(null)}>关闭</button></div>
              {selectedArtifact.binary ? (
                <p>二进制内容不在页面执行或解码。</p>
              ) : (
                <>
                  {selectedArtifact.preview_kind === "pdf_text" && (
                    <p className="hint">以下为 PDF 中实际解析出的文本。</p>
                  )}
                  <ValueView value={selectedArtifact.content} />
                </>
              )}
              {selectedArtifact.metadata.derived_from.length > 0 && (
                <details>
                  <summary>基于 {selectedArtifact.metadata.derived_from.length} 个输入生成</summary>
                  {selectedArtifact.metadata.derived_from.map((source) => (
                    <code key={`${source.artifact_id}-${source.path}`}>{source.path}</code>
                  ))}
                </details>
              )}
              {selectedArtifact.truncated && <p className="hint">仅展示前 {selectedArtifact.returned_bytes} 字节。</p>}
            </section>
          )}
        </aside>
      </main>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="metric"><span>{label}</span><strong>{value}</strong></div>;
}

function TraceTreeNodeView({ node }: { node: SpanTreeNode }) {
  const attributeEntries = Object.entries(node.span.attributes);
  return (
    <article
      className={`trace-node trace-${node.span.status}`}
      style={{ marginLeft: `${node.depth * 18}px` }}
    >
      <div className="trace-node-head">
        <div>
          <strong>{node.span.name}</strong>
          <small>+{node.offsetMs} ms</small>
        </div>
        <span>{node.span.duration_ms.toFixed(1)} ms</span>
      </div>
      <small className="trace-node-meta">
        span {node.span.span_id.slice(0, 8)}
        {node.span.parent_span_id ? ` · parent ${node.span.parent_span_id.slice(0, 8)}` : ""}
      </small>
      {attributeEntries.length > 0 && (
        <details className="trace-attributes">
          <summary>{attributeEntries.length} 个低敏属性</summary>
          <dl>
            {attributeEntries.map(([name, value]) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{formatAttributeValue(value)}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
      {node.children.map((child) => (
        <TraceTreeNodeView key={child.span.span_id} node={child} />
      ))}
    </article>
  );
}

function RunPipelineCard({ run }: { run: RunPipeline }) {
  return (
    <article className={`pipeline-run pipeline-${run.status}`}>
      <header className="pipeline-run-head">
        <div>
          <strong>Run {run.index}</strong>
          <span className={`turn-status status-${run.status}`}>{run.status}</span>
        </div>
        <div className="turn-meta">
          {run.model && <span>{run.model}</span>}
          <span>{run.workspacePath}</span>
          {run.startedAt && <span>{new Date(run.startedAt).toLocaleTimeString()}</span>}
        </div>
      </header>
      <p className="pipeline-run-input"><span className="turn-label">用户输入</span>{run.input}</p>
      <div className="pipeline-stages">
        {run.preTurnStages.map((stage) => <PipelineStageView key={stage.id} stage={stage} />)}
        {run.turns.map((turn) => (
          <section className="pipeline-turn" key={`${run.runId}-${turn.turnNumber}`}>
            <header className="pipeline-turn-head">
              <strong>Model Turn {turn.turnNumber}</strong>
              {turn.turnId && <code>{turn.turnId.slice(0, 8)}</code>}
            </header>
            {turn.stages.map((stage) => <PipelineStageView key={stage.id} stage={stage} />)}
          </section>
        ))}
        {run.orphanStages.map((stage) => <PipelineStageView key={stage.id} stage={stage} />)}
        {run.terminalStages.map((stage) => <PipelineStageView key={stage.id} stage={stage} />)}
      </div>
      {run.output && (
        <footer className="pipeline-run-output">
          <span className="turn-label">Run 输出</span>
          <ValueView value={run.output} />
        </footer>
      )}
      <footer className="turn-foot">run {run.runId.slice(0, 8)} · {countPipelineStages(run)} 个阶段</footer>
    </article>
  );
}

function PipelineStageView({ stage }: { stage: PipelineStage }) {
  return (
    <details className={`pipeline-stage stage-${stage.category} stage-${stage.status}`} open>
      <summary>
        <span className="pipeline-stage-label">{stage.label}</span>
        <span className="pipeline-stage-subtitle">{stage.subtitle}</span>
        <span className={`sensitivity ${stage.sensitivity}`}>{stage.sensitivity}</span>
        <time>{new Date(stage.occurredAt).toLocaleTimeString()}</time>
      </summary>
      {stage.highlights.length > 0 && (
        <dl className="pipeline-highlights">
          {stage.highlights.map((item) => (
            <div key={`${stage.id}-${item.key}`}>
              <dt>{item.key}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      )}
      <PipelineBodyView body={stage.body} />
      {stage.body.kind === "llm_request" && (
        <details className="pipeline-events" open>
          <summary>发给模型的完整请求</summary>
          <JsonView value={llmRequestSnapshot(stage.body)} />
        </details>
      )}
      <details className="pipeline-events">
        <summary>
          {stage.body.kind === "llm_request"
            ? `原始 ${stage.eventTypes.join(", ")} 元数据 · #${stage.sequence}`
            : `${stage.eventTypes.join(", ")} · #${stage.sequence}`}
        </summary>
        <JsonView value={stage.events.map((event) => ({
          id: event.id,
          type: event.type,
          sequence: event.sequence,
          model_call_id: event.model_call_id,
          approval_id: event.approval_id,
          sensitivity: event.sensitivity,
          payload: event.payload,
        }))} />
      </details>
    </details>
  );
}

function PipelineBodyView({ body }: { body: PipelineBody }) {
  if (body.kind === "none") return null;
  if (body.kind === "text") return <pre className="pipeline-body">{body.text}</pre>;
  if (body.kind === "deltas") {
    return (
      <div className="pipeline-body">
        <p className="hint">{body.count} 个 message.delta</p>
        <pre>{body.text || "—"}</pre>
      </div>
    );
  }
  if (body.kind === "usage") {
    return (
      <div className="pipeline-body">
        <p className="usage-line">{formatUsageLine(body.usage)}</p>
        {body.extras && <JsonView value={body.extras} />}
      </div>
    );
  }
  if (body.kind === "tool") {
    return (
      <div className="pipeline-body">
        {body.arguments && (
          <details open>
            <summary>arguments</summary>
            <JsonView value={body.arguments} />
          </details>
        )}
        {body.output && (
          <details open>
            <summary>{body.isError ? "error output" : "result"}</summary>
            <ValueView value={body.output} />
          </details>
        )}
        {body.extras.length > 0 && (
          <details>
            <summary>审批 / 策略 / 合约</summary>
            <JsonView value={body.extras} />
          </details>
        )}
      </div>
    );
  }
  if (body.kind === "llm_request") {
    return (
      <div className="pipeline-body llm-request">
        {!body.recorded && (
          <p className="hint">
            这次调用的原始 model.started 只有元数据。下面根据 run.started 的指令/消息，以及当前 Runtime 的工具契约重建发给模型的请求。
          </p>
        )}
        <section className="llm-request-block">
          <header>系统指令</header>
          <pre>{body.instructions || "—"}</pre>
        </section>
        {body.items.map((item, index) => (
          <section className="llm-request-block" key={`${item.kind}-${item.call_id ?? index}`}>
            <header>{llmRequestItemLabel(item)}</header>
            <ValueView value={item.kind === "tool_call" ? item.arguments : item.content} />
          </section>
        ))}
        {body.items.length === 0 && (
          <section className="llm-request-block">
            <header>消息</header>
            <pre>—</pre>
          </section>
        )}
        {body.tools.length > 0 && (
          <details className="llm-request-block" open={body.tools.length <= 12}>
            <summary>工具（{body.tools.length}）</summary>
            {body.tools.map((tool) => (
              <div className="llm-tool" key={tool.name}>
                <strong>{tool.name}</strong>
                {tool.description && <p>{tool.description}</p>}
                {tool.input_schema != null && (
                  <details>
                    <summary>input_schema</summary>
                    <JsonView value={tool.input_schema} />
                  </details>
                )}
              </div>
            ))}
          </details>
        )}
      </div>
    );
  }
  return (
    <div className="pipeline-body">
      {body.title && <p className="hint">{body.title}</p>}
      <JsonView value={body.value} />
    </div>
  );
}

function SessionHeader({ overview }: { overview: SessionOverview }) {
  return (
    <section className="session-header">
      <div className="session-grid">
        <div><span>会话 ID</span><code>{overview.conversationId}</code></div>
        <div><span>工作区</span><code>{describeWorkspace(overview.workspaceRoot, overview.workspacePath)}</code></div>
        <div><span>状态</span><strong>{overview.latestStatus}</strong></div>
        <div><span>模型</span><strong>{overview.model ?? "—"}</strong></div>
        <div><span>轮次</span><strong>{overview.runCount}</strong></div>
        <div><span>消息</span><strong>{overview.messageCount}</strong></div>
        <div><span>Token</span><strong>{overview.totalTokens || "—"}</strong></div>
        <div><span>成本</span><strong>{formatTurnCost(overview.totalCostUsd > 0 ? overview.totalCostUsd : null)}</strong></div>
      </div>
      <p className="session-time">
        {overview.startedAt ? new Date(overview.startedAt).toLocaleString() : "—"}
        {overview.endedAt ? ` → ${new Date(overview.endedAt).toLocaleString()}` : ""}
      </p>
    </section>
  );
}

function TurnCard({ turn }: { turn: ConversationTurn }) {
  return (
    <article className={`turn-card turn-${turn.status}`}>
      <header className="turn-head">
        <div>
          <strong>第 {turn.index} 轮</strong>
          <span className={`turn-status status-${turn.status}`}>{turn.status}</span>
        </div>
        <div className="turn-meta">
          <span>{formatTurnDuration(turn.durationMs)}</span>
          {turn.provider && <span>{turn.provider}</span>}
          {turn.model && <span>{turn.model}</span>}
          {turn.totalTokens !== null && <span>{turn.totalTokens} tok</span>}
          {turn.costUsd !== null && <span>{formatTurnCost(turn.costUsd)}</span>}
        </div>
      </header>
      <p className="turn-workspace">cwd {formatWorkspacePath(turn.workspacePath)}</p>
      <div className="transcript">
        {(turn.steps.length > 0 ? turn.steps : fallbackSteps(turn)).map((step, index) => (
          <TranscriptStepView key={`${turn.runId}-${index}`} step={step} />
        ))}
      </div>
      {(turn.error || turn.pausedReason) && (
        <p className="turn-note">{turn.error ?? turn.pausedReason}</p>
      )}
      <footer className="turn-foot">
        run {turn.runId.slice(0, 8)}
        {turn.startedAt && <> · {new Date(turn.startedAt).toLocaleTimeString()}</>}
      </footer>
    </article>
  );
}

function fallbackSteps(turn: ConversationTurn): TranscriptStep[] {
  return [
    { kind: "user", content: turn.input, at: turn.startedAt },
    {
      kind: "assistant",
      provider: turn.provider,
      model: turn.model,
      text: turn.output,
      toolCalls: [],
      usage:
        turn.totalTokens === null
          ? null
          : {
              inputTokens: turn.inputTokens ?? 0,
              outputTokens: turn.outputTokens ?? 0,
              totalTokens: turn.totalTokens,
              costUsd: turn.costUsd,
            },
      at: turn.endedAt ?? turn.startedAt,
    },
  ];
}

function TranscriptStepView({ step }: { step: TranscriptStep }) {
  if (step.kind === "user") {
    return (
      <article className="transcript-step transcript-user">
        <span className="turn-label">user</span>
        <pre>{step.content}</pre>
        <time>{new Date(step.at).toLocaleTimeString()}</time>
      </article>
    );
  }
  if (step.kind === "assistant") {
    return (
      <article className="transcript-step transcript-assistant">
        <span className="turn-label">
          assistant
          {step.provider ? ` · ${step.provider}` : ""}
          {step.model ? ` · ${step.model}` : ""}
        </span>
        {step.toolCalls.length > 0 && (
          <div className="tool-call-list">
            {step.toolCalls.map((call) => (
              <details className="tool-call" key={call.callId} open>
                <summary>{call.name}</summary>
                {call.arguments && <JsonView value={call.arguments} />}
              </details>
            ))}
          </div>
        )}
        {step.text && <pre>{step.text}</pre>}
        {step.usage && <p className="usage-line">{formatUsageLine(step.usage)}</p>}
        <time>{new Date(step.at).toLocaleTimeString()}</time>
      </article>
    );
  }
  return (
    <article className={`transcript-step transcript-tool ${step.step.isError ? "tool-error" : ""}`}>
      <span className="turn-label">
        tool · {step.step.name} · {step.step.status}
      </span>
      {step.step.arguments && (
        <details className="tool-call" open>
          <summary>arguments</summary>
          <JsonView value={step.step.arguments} />
        </details>
      )}
      {step.step.output && <ValueView value={step.step.output} />}
      <time>{new Date(step.step.at).toLocaleTimeString()}</time>
    </article>
  );
}

function EventCard({ event }: { event: AgentEvent }) {
  const label = event.type.replaceAll(".", " / ");
  const message = eventSummary(event);
  return (
    <article className={`event event-${event.type.split(".")[0]}`}>
      <div className="event-marker" />
      <div>
        <div className="event-heading">
          <strong>{label}</strong>
          <span className={`sensitivity ${event.sensitivity}`}>{event.sensitivity}</span>
          <time>{new Date(event.occurred_at).toLocaleTimeString()}</time>
        </div>
        {message && <p>{message}</p>}
        <small>run {event.run_id.slice(0, 8)} · #{event.sequence} · schema {event.schema_version}</small>
      </div>
    </article>
  );
}

function eventSummary(event: AgentEvent): string {
  const payload = event.payload;
  if (event.type === "message.delta") return stringValue(payload.delta, "生成文本增量");
  if (event.type === "message.completed") return stringValue(payload.content, "消息完成");
  if (event.type === "tool.started") return `开始工具 ${stringValue(payload.name)}`;
  if (event.type === "tool.progress") return stringValue(payload.message, "工具正在执行");
  if (event.type === "tool.completed") return `工具完成 ${stringValue(payload.name)}`;
  if (event.type === "tool.approval_required") return stringValue((payload.preview as Record<string, unknown> | undefined)?.summary, "等待审批");
  if (event.type === "run.failed") return stringValue(payload.error, "运行失败");
  if (event.type === "run.cancelled") return "用户已取消运行";
  if (event.type === "artifact.created") return `产物 ${stringValue(payload.filename)}`;
  if (event.type === "run.paused") return "等待用户审批";
  return "";
}

interface GitChanges {
  status: Array<Record<string, string>>;
  diff: string;
  truncated: boolean;
}

function latestGitChanges(events: AgentEvent[]): GitChanges | null {
  for (const event of [...events].reverse()) {
    if (event.type !== "tool.completed") continue;
    const call = event.payload.call;
    if (
      !call
      || typeof call !== "object"
      || (call as Record<string, unknown>).name !== "inspect_git_changes"
      || typeof event.payload.output !== "string"
    ) continue;
    try {
      const parsed = JSON.parse(event.payload.output) as Record<string, unknown>;
      if (
        !Array.isArray(parsed.status)
        || typeof parsed.diff !== "string"
        || typeof parsed.truncated !== "boolean"
      ) continue;
      return {
        status: parsed.status as Array<Record<string, string>>,
        diff: parsed.diff,
        truncated: parsed.truncated,
      };
    } catch {
      continue;
    }
  }
  return null;
}

function conversationLocation(item: ConversationSummary): string {
  return describeWorkspace(item.workspace_root ?? "", item.workspace_path);
}

function describeWorkspace(root: string, relative: string): string {
  const trimmed = root.trim();
  if (!trimmed) return formatWorkspacePath(relative);
  if (relative && relative !== "." && relative !== "") return `${trimmed} / ${relative}`;
  return trimmed;
}

function formatWorkspacePath(path: string): string {
  if (path === "" || path === ".") return "工作区根目录";
  return path;
}

function summarize(
  events: AgentEvent[],
  runCount: number,
  stageCount: number,
  overview: SessionOverview | null,
) {
  const tokens = overview?.totalTokens ?? 0;
  const cost = overview?.totalCostUsd ?? 0;
  const last = events.at(-1);
  const status =
    overview?.latestStatus ??
    (last?.type.startsWith("run.") ? last.type.slice(4) : runCount > 0 ? "loaded" : "idle");
  const started = events.find((event) => event.type === "run.started");
  const durationMs = started && last ? Date.parse(last.occurred_at) - Date.parse(started.occurred_at) : 0;
  return { tokens, cost, status, duration: durationMs > 0 ? `${durationMs} ms` : "—", runCount, stageCount };
}

function formatBytes(value: number): string {
  return value < 1024 ? `${value} B` : `${(value / 1024).toFixed(1)} KiB`;
}

function formatLatency(value: number | undefined): string {
  return value === undefined ? "—" : `${value.toFixed(1)} ms`;
}

export default App;
