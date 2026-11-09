import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { AgentApi, ApiFailure } from "./api";
import { ApiExchanges } from "./ApiExchanges";
import { ConversationBrowser } from "./ConversationBrowser";
import { ExecutionExplorer } from "./ExecutionExplorer";
import { GaiaBrowser } from "./GaiaBrowser";
import { GaiaStageDetail } from "./GaiaStageDetail";
import type { GaiaDetail } from "./gaiaRecords";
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
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => window.innerWidth <= 760);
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
  const [activeView, setActiveView] = useState("execution");
  const [showSessions, setShowSessions] = useState(true);
  const [recordKind, setRecordKind] = useState("ordinary");
  const [gaia, setGaia] = useState<GaiaDetail | null>(null);
  const loadSequence = useRef(0);

  const turns = useMemo(() => buildConversationTurns(events, projection), [events, projection]);
  const sessionOverview = useMemo(() => buildSessionOverview(events, projection), [events, projection]);
  const pipelines = useMemo(() => buildExecutionPipeline(events, gaia ? [] : toolContracts), [events, toolContracts, gaia]);
  const pipelineStageCount = pipelines.reduce((sum, run) => sum + countPipelineStages(run), 0);
  const gitChanges = latestGitChanges(events);
  const stats = summarize(events, pipelines.length, pipelineStageCount, sessionOverview);
  const latencyRows = selectKeyLatencies(traceSnapshot?.latency ?? []);
  const traceErrors = countTraceErrors(traceSnapshot?.spans ?? []);
  const traceForest = useMemo(() => buildSpanForest(traceSnapshot?.spans ?? []), [traceSnapshot]);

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
    const sequence = ++loadSequence.current;
    await perform(async () => {
      const [view, timeline, nextArtifacts, nextSources, nextTrace] = await Promise.all([
        api.conversation(id), api.timeline(id, includeRestricted), api.artifacts(id),
        api.sources(id, includeRestricted), api.observability(id),
      ]);
      if (sequence !== loadSequence.current) return;
      setConversation(id);
      setGaia(null);
      setShowSessions(false);
      setActiveView("execution");
      setConversationInput(id);
      setProjection(view.conversation);
      setEvents(timeline.length > 0 ? timeline : view.events);
      setRunId(view.conversation.runs.at(-1)?.run_id ?? timeline.at(-1)?.run_id ?? null);
      setSelectedArtifact(null);
      setArtifacts(nextArtifacts); setSources(nextSources); setTraceSnapshot(nextTrace);
      setNotice(`已加载 ${timeline.length} 条 AgentEvent，按执行链路结构化展示。`);
    });
  }

  async function refreshObservability(id = conversation) {
    if (gaia) {
      setNotice("历史 GAIA Span 不保证持久化；API 原始收发可在对应标签查看，未采集的数据不能补造。");
      return;
    }
    setTraceSnapshot(await api.observability(id ?? undefined));
  }

  async function loadGaia(id: string) {
    const sequence = ++loadSequence.current;
    setNotice("正在读取 GAIA 历史现场，不会重新执行任务。");
    await perform(async () => {
      const detail = await api.gaiaAttempt(id, includeRestricted);
      const [files, references] = await Promise.allSettled([
        api.gaiaArtifacts(id, includeRestricted), api.gaiaSources(id, includeRestricted),
      ]);
      if (sequence !== loadSequence.current) return;
      setGaia(detail); setConversation(detail.attempt.conversation_id); setRunId(detail.attempt.run_id);
      setEvents(detail.events); setProjection(null); setSelectedArtifact(null); setTraceSnapshot(null);
      setArtifacts(files.status === "fulfilled" ? files.value : []);
      setSources(references.status === "fulfilled" ? references.value : []);
      setShowSessions(false); setActiveView("execution");
      setNotice(`已加载 GAIA ${detail.events.length} 条可见事件，${detail.deferred_count} 条大正文按步骤读取。`
        + (files.status === "rejected" || references.status === "rejected" ? " 来源或文件索引读取失败；执行记录仍可核验。" : ""));
    });
  }

  async function refreshConversation() {
    if (gaia) { await loadGaia(gaia.attempt.attempt_id); return; }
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
    await perform(async () => setSelectedArtifact(gaia
      ? await api.gaiaPreview(gaia.attempt.attempt_id, artifact.artifact_id, includeRestricted)
      : await api.preview(conversation, artifact.artifact_id)));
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

  const recordNavigation = <>
    <button aria-pressed={recordKind === "ordinary"} className={recordKind === "ordinary" ? "active" : ""} onClick={() => setRecordKind("ordinary")}>普通会话</button>
    <button aria-pressed={recordKind === "gaia"} className={recordKind === "gaia" ? "active" : ""} onClick={() => setRecordKind("gaia")}>GAIA 评测</button>
  </>;
  const recordUtilities = <div className="record-utilities">
    <details className="connection-settings"><summary>连接设置</summary><section>
      <label htmlFor="token">访问令牌</label>
      <input id="token" type="password" autoComplete="off" value={token} onChange={event => setToken(event.target.value)} placeholder="本机可留空" />
      <p className="hint">页面打开后直接读取本机服务。只有配置了访问令牌时才填写，令牌只留在当前页面内存。</p>
    </section></details>
    <details className="sidebar-options"><summary>按 ID 加载 / 全文搜索</summary>
      <section><label htmlFor="conversation-id">会话 ID</label>
        <form className="row" onSubmit={loadConversationById}>
          <input id="conversation-id" value={conversationInput} onChange={event => setConversationInput(event.target.value)} placeholder="conversation-uuid" />
          <button type="submit" className="secondary">加载</button>
        </form>
      </section>
      <section><label htmlFor="search">按内容搜索</label>
        <form className="row" onSubmit={search}>
          <input id="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="消息关键词" />
          <button type="submit" className="secondary">搜索</button>
        </form>
        <div className="search-results">{hits.map(hit => <button key={hit.event_id} className="search-hit" onClick={() => loadConversation(hit.conversation_id)}>
          <strong>{hit.role === "user" ? "你" : "Agent"}</strong><span>{hit.snippet}</span>
        </button>)}</div>
      </section>
    </details>
    <section className="identity"><label className="restricted-toggle">
      <input type="checkbox" checked={includeRestricted} onChange={event => setIncludeRestricted(event.target.checked)} />刷新时显示 restricted 事件
    </label></section>
  </div>;
  const browserChrome = { navigation: recordNavigation, utilities: recordUtilities, sidebarCollapsed,
    onSidebarToggle: () => setSidebarCollapsed(current => !current) };

  return (
    <div className="shell">
      <header className="topbar">
        <div>
          <span className="eyebrow">MY AGENT / OBSERVABILITY</span>
          <h1>可观测工作台</h1>
        </div>
        <div className="topbar-navigation">
          <button className={showSessions ? "active" : ""} onClick={() => setShowSessions(true)}>记录列表</button>
          {conversation && <button className={!showSessions ? "active" : ""} onClick={() => setShowSessions(false)}>当前执行详情</button>}
        </div>
        <div className={`connection ${protocol ? "online" : ""}`}>
          <span /> {protocol ? `API ${protocol.api_version} · Event ${protocol.event_schema_version}` : "正在读取"}
        </div>
      </header>

      <main className={`workbench ${showSessions ? "records-mode" : "detail-mode"}`}>
        <aside className="records-page" aria-label="观测记录列表" hidden={!showSessions}>
          {recordKind === "ordinary" ? <ConversationBrowser {...browserChrome} items={recent} selected={gaia ? null : conversation} onSelect={loadConversation}
            scopeHint="最近 100 个系统会话；筛选仅作用于已加载列表。" onRefresh={() => perform(refreshRecent)} refreshDisabled={!protocol} />
            : <GaiaBrowser {...browserChrome} api={api} selected={gaia?.attempt.attempt_id} onSelect={loadGaia} />}
        </aside>

        <section className="workspace" aria-label="执行记录详情" hidden={showSessions}>
          <header className="detail-page-heading">
            <button className="ghost back-to-records" onClick={() => setShowSessions(true)}>← 返回记录列表</button>
            <h2 title={gaia?.attempt.question || pipelines.at(-1)?.input}>{gaia?.attempt.question || pipelines.at(-1)?.input || "执行详情"}</h2>
            <details className="detail-identifiers"><summary>标识与可见范围</summary>
              <dl><dt>Conversation</dt><dd><code>{conversation ?? "—"}</code></dd><dt>Run</dt><dd><code>{runId ?? "—"}</code></dd></dl>
              <label><input type="checkbox" checked={includeRestricted} onChange={event => setIncludeRestricted(event.target.checked)} />包含 restricted 事件（刷新后生效）</label>
              <button className="ghost" onClick={refreshConversation}>刷新当前记录</button>
            </details>
          </header>
          <div className="metrics">
            <Metric label="状态" value={stats.status} />
            <Metric label="Run" value={String(pipelines.length)} />
            <Metric label="链路阶段" value={String(pipelineStageCount)} />
            <Metric label="Token" value={stats.tokens.toLocaleString()} />
            <Metric label="估算成本" value={`$${stats.cost.toFixed(6)}`} />
            <Metric label="会话延迟" value={stats.duration} />
            <Metric label="Trace 错误" value={gaia ? "未采集" : String(traceErrors)} />
          </div>

          <nav className="view-tabs" aria-label="观测视图">
            {[["execution", "执行过程"], ["api", "API 收发"], ["trace", "耗时与 Trace"], ["resources", "来源与文件"], ["raw", "原始记录"]].map(([id, label]) => (
              <button key={id} aria-current={activeView === id ? "page" : undefined}
                className={activeView === id ? "active" : ""} onClick={() => setActiveView(id)}>{label}</button>
            ))}
          </nav>
          <div className="view-content">
          {gaia && <section className="archive-notice">
            <strong>GAIA {gaia.attempt.level ? `L${gaia.attempt.level}` : ""} · 只读历史现场</strong>
            <span title={gaia.attempt.batch}>{gaia.attempt.batch}</span>
            <small>原始判分：{gaia.attempt.original_score === true ? "通过" : gaia.attempt.original_score === false ? "未通过" : "未记录"}。
              含复测 / 改写 / 诊断记录，以实际输入为准，不合并计分。</small>
          </section>}
          {activeView === "trace" && latencyRows.length > 0 && (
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

          <div hidden={activeView !== "api"}><ApiExchanges api={api} conversation={conversation} /></div>

          <section className="pipeline panel" aria-label="执行链路" hidden={activeView !== "execution"}>
            <div className="section-title">
              <div><span className="eyebrow">EXECUTION TRACE</span><h2>执行链路</h2></div>
              {conversation && <button className="ghost" onClick={refreshConversation}>从事实源刷新</button>}
            </div>
            <p className="hint pipeline-hint">
              先选运行，再选步骤查看完整内容。步骤列表与详情分别滚动；记录未被删减。
            </p>
            <ExecutionExplorer key={gaia?.attempt.attempt_id ?? conversation} runs={pipelines} renderStage={stage => gaia
              ? <GaiaStageDetail key={stage.id} api={api} attempt={gaia.attempt.attempt_id} events={events}
                  stage={stage} restricted={includeRestricted} render={full => <PipelineStageView stage={full} />} />
              : <PipelineStageView stage={stage} />} />
          </section>

          {activeView === "raw" && <section className="panel raw-records">
            <h2>原始记录</h2>
            {gaia && <>
              <p className="hint">当前索引有 {gaia.deferred_count} 条大正文按需加载。下载包含完整正文；restricted 事件遵循可见范围开关及刷新时的范围。</p>
              <button onClick={() => perform(() => api.gaiaDownload(gaia.attempt.attempt_id, includeRestricted))}>下载完整原始事件</button>
              <details><summary>批次配置与原始判分</summary><JsonView value={{ manifest: gaia.manifest, result: gaia.result,
                task_id: gaia.attempt.task_id, events_path: gaia.attempt.database, warnings: gaia.warnings }} /></details>
            </>}
            {sessionOverview && <SessionHeader overview={sessionOverview} />}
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
          </section>}

          {activeView === "trace" && (
          <section className="traces panel" aria-label="Trace 时间线">
            <div className="section-title">
              <div><span className="eyebrow">REDACTED OTEL</span><h2>Trace 树</h2></div>
              <button className="ghost" onClick={() => perform(refreshObservability)} disabled={!conversation}>
                刷新 Trace
              </button>
            </div>
            <div className="trace-tree">
              {!traceForest.length && <div className="empty">{gaia ? "历史 Span 未保存在当前进程中；事件时间戳与已采集的 API 收发仍可核验。" : "加载会话后，安全 Span 会出现在这里。"}</div>}
              {traceForest.map((node) => (
                <TraceTreeNodeView key={node.span.span_id} node={node} />
              ))}
            </div>
          </section>)}

          {activeView === "resources" && gitChanges && (
            <section className="changes panel" aria-label="代码变更">
              <div className="section-title">
                <div><span className="eyebrow">GIT / READ ONLY</span><h2>代码变更</h2></div>
              </div>
              <p className="hint">{gitChanges.status.length} 个工作区变更</p>
              <pre className="diff">{gitChanges.diff || "当前没有文本差异。"}</pre>
              {gitChanges.truncated && <p className="hint">差异过长，当前只显示有界预览。</p>}
            </section>
          )}

          {activeView === "resources" && (
        <aside className="artifacts panel">
          <div className="resource-catalog">
          <section className="resource-group" aria-label="外部来源">
          <div className="section-title">
            <h2>来源 <small>{sources.length}</small></h2>
          </div>
          <div className="resource-items">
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
          </div>
          </section>
          <section className="resource-group" aria-label="归档文件">
          <div className="section-title"><h2>Artifacts <small>{artifacts.length}</small></h2></div>
          <div className="resource-items">
          {artifacts.length === 0 && <div className="empty">当前会话还没有产物。</div>}
          {artifacts.map((artifact) => (
            <article className="artifact" key={`${artifact.event_id}-${artifact.artifact_id}`}>
              <strong>{artifact.filename}</strong>
              <span>{artifact.media_type} · {formatBytes(artifact.total_bytes)}</span>
              <code title={artifact.artifact_id}>{artifact.artifact_id.slice(0, 22)}…</code>
              <div className="row">
                <button className="secondary" onClick={() => inspectArtifact(artifact)}>预览</button>
                <button className="ghost" onClick={() => perform(async () => {
                  if (gaia) await api.gaiaDownload(gaia.attempt.attempt_id, includeRestricted, artifact);
                  else if (conversation) await api.download(conversation, artifact);
                })}>下载</button>
              </div>
            </article>
          ))}
          </div>
          </section>
          </div>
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
        </aside>)}
          </div>
        </section>
      </main>
      <footer className="status workbench-status" role="status"><p>{notice}</p></footer>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="metric"><span>{label}</span><strong title={value}>{value}</strong></div>;
}

function TraceTreeNodeView({ node }: { node: SpanTreeNode }) {
  const attributeEntries = Object.entries(node.span.attributes);
  return (
    <article
      className={`trace-node trace-${node.span.status}`}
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

function PipelineStageView({ stage }: { stage: PipelineStage }) {
  const [tab, setTab] = useState("content");
  return (
    <details className={`pipeline-stage stage-${stage.category} stage-${stage.status}`} open>
      <summary>
        <span className="pipeline-stage-label">{stage.label}</span>
        <span className="pipeline-stage-subtitle">{stage.subtitle}</span>
        <span className={`sensitivity ${stage.sensitivity}`}>{stage.sensitivity}</span>
        <time>{new Date(stage.occurredAt).toLocaleTimeString()}</time>
      </summary>
      <nav className="node-tabs" aria-label="节点详情视图">
        {[["content", "内容"], ["metadata", "元信息"], ...(stage.body.kind === "llm_request" ? [["request", "完整请求"]] : []), ["raw", "原始事件"]].map(([id, name]) =>
          <button key={id} aria-pressed={tab === id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}>{name}</button>)}
      </nav>
      {tab === "metadata" && stage.highlights.length > 0 && (
        <dl className="pipeline-highlights">
          {stage.highlights.map((item) => (
            <div key={`${stage.id}-${item.key}`}>
              <dt>{item.key}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {tab === "metadata" && <dl className="node-metadata"><dt>状态</dt><dd>{stage.status}</dd><dt>时间</dt><dd>{stage.occurredAt}</dd>
        <dt>事件类型</dt><dd>{stage.eventTypes.join(", ")}</dd><dt>敏感级别</dt><dd>{stage.sensitivity}</dd></dl>}
      {tab === "content" && <PipelineBodyView body={stage.body} />}
      {tab === "request" && stage.body.kind === "llm_request" && (
        <details className="pipeline-events" open>
          <summary>发给模型的完整请求</summary>
          <JsonView value={llmRequestSnapshot(stage.body)} />
        </details>
      )}
      {tab === "raw" && <details className="pipeline-events" open>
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
      </details>}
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
  const duration = durationMs >= 60000 ? `${Math.floor(durationMs / 60000)}m ${Math.floor(durationMs % 60000 / 1000)}s`
    : durationMs > 0 ? formatTurnDuration(durationMs) : "—";
  return { tokens, cost, status, duration, runCount, stageCount };
}

function formatBytes(value: number): string {
  return value < 1024 ? `${value} B` : `${(value / 1024).toFixed(1)} KiB`;
}

function formatLatency(value: number | undefined): string {
  return value === undefined ? "—" : `${value.toFixed(1)} ms`;
}

export default App;
