import { ChangeEvent, FormEvent, useMemo, useState } from "react";

import { AgentApi, ApiFailure } from "./api";
import type {
  AgentEvent,
  ArtifactMetadata,
  ArtifactPreview,
  ObservabilitySnapshot,
  Project,
  ProjectAttachment,
  ProtocolView,
  SearchHit,
  SourceView,
} from "./protocol";
import { conversationId, numberValue, pendingApproval, stringValue } from "./protocol";

function App() {
  const [token, setToken] = useState("");
  const api = useMemo(() => new AgentApi(token), [token]);
  const [protocol, setProtocol] = useState<ProtocolView | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);
  const [newProjectName, setNewProjectName] = useState("");
  const [projectInstructions, setProjectInstructions] = useState("");
  const [input, setInput] = useState("");
  const [steering, setSteering] = useState("");
  const [conversation, setConversation] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [artifacts, setArtifacts] = useState<ArtifactMetadata[]>([]);
  const [sources, setSources] = useState<SourceView[]>([]);
  const [selectedArtifact, setSelectedArtifact] = useState<ArtifactPreview | null>(null);
  const [traceSnapshot, setTraceSnapshot] = useState<ObservabilitySnapshot | null>(null);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [includeRestricted, setIncludeRestricted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("先连接 Runtime，再开始一段会话。");

  const approval = pendingApproval(events);
  const gitChanges = latestGitChanges(events);
  const stats = summarize(events);
  const runLatency = traceSnapshot?.latency.find((item) => item.name === "agent.run");

  async function connect() {
    await perform(async () => {
      const discovered = await api.protocol();
      const availableProjects = await api.projects();
      setProtocol(discovered);
      setProjects(availableProjects);
      setNotice(`已连接 API v${discovered.api_version} · Event v${discovered.event_schema_version}`);
    });
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const content = input.trim();
    if (!content || busy) return;
    setInput("");
    setBusy(true);
    setNotice(conversation ? "正在继续会话…" : "正在创建会话…");
    if (!conversation) {
      setEvents([]);
      setArtifacts([]);
      setSources([]);
      setSelectedArtifact(null);
    }
    try {
      let receivedConversation = conversation;
      const receive = (next: AgentEvent) => {
        setEvents((current) => [...current, next]);
        setRunId(next.run_id);
        receivedConversation = conversationId(next);
        setConversation(receivedConversation);
      };
      if (conversation) await api.streamFollowUp(conversation, content, receive);
      else await api.streamStart(content, receive, selectedProject?.project_id);
      setNotice("本轮已到达安全停止点。");
      if (receivedConversation) await refreshArtifacts(receivedConversation);
      if (receivedConversation) await refreshSources(receivedConversation);
      if (receivedConversation) await refreshObservability(receivedConversation);
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  async function loadConversation(id: string) {
    await perform(async () => {
      const timeline = await api.timeline(id, includeRestricted);
      setConversation(id);
      setEvents(timeline);
      setRunId(timeline.at(-1)?.run_id ?? null);
      await refreshArtifacts(id);
      await refreshSources(id);
      await refreshObservability(id);
      setNotice("已从 AgentEvent 重建会话时间线。");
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

  async function search(event: FormEvent) {
    event.preventDefault();
    if (!query.trim()) return;
    await perform(async () => {
      setHits(await api.search(query.trim()));
      setNotice("搜索结果来自可丢弃的消息投影。");
    });
  }

  async function createProject(event: FormEvent) {
    event.preventDefault();
    if (!newProjectName.trim()) return;
    await perform(async () => {
      const project = await api.createProject(newProjectName.trim(), "");
      setProjects((current) => [project, ...current]);
      selectProject(project);
      setNewProjectName("");
      setNotice("项目已创建，可以上传材料并开始任务。");
    });
  }

  function selectProject(project: Project) {
    setSelectedProject(project);
    setProjectInstructions(project.instructions);
    setConversation(null);
    setRunId(null);
    setEvents([]);
    setArtifacts([]);
    setSources([]);
    setSelectedArtifact(null);
  }

  async function saveProjectInstructions() {
    if (!selectedProject) return;
    await perform(async () => {
      const updated = await api.updateProject(selectedProject.project_id, projectInstructions);
      setSelectedProject(updated);
      setProjects((current) =>
        current.map((project) => (project.project_id === updated.project_id ? updated : project)),
      );
      setNotice("项目指令已保存，后续 Run 会自动带入。");
    });
  }

  async function uploadAttachment(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!selectedProject || !file) return;
    await perform(async () => {
      await api.uploadAttachment(selectedProject.project_id, file);
      await refreshProject(selectedProject.project_id);
      setNotice("附件已进入项目工作区。");
    });
  }

  async function removeAttachment(attachment: ProjectAttachment) {
    if (!selectedProject) return;
    await perform(async () => {
      const updated = await api.removeAttachment(
        selectedProject.project_id,
        attachment.attachment_id,
      );
      setSelectedProject(updated);
      setProjects((current) =>
        current.map((project) => (project.project_id === updated.project_id ? updated : project)),
      );
      setNotice("附件引用已删除，历史事实仍保留用于审计。");
    });
  }

  async function refreshProject(projectId: string) {
    const available = await api.projects();
    setProjects(available);
    const updated = available.find((project) => project.project_id === projectId) ?? null;
    setSelectedProject(updated);
    if (updated) setProjectInstructions(updated.instructions);
  }

  async function decide(decision: "approve" | "deny") {
    if (!approval) return;
    await perform(async () => {
      const updated = await api.resume(approval.runId, decision, approval.preview.action_digest);
      setEvents(updated);
      setRunId(updated.at(-1)?.run_id ?? approval.runId);
      if (conversation) await refreshArtifacts(conversation);
      if (conversation) await refreshSources(conversation);
      setNotice(decision === "approve" ? "动作已批准并继续。" : "动作已拒绝。");
    });
  }

  async function cancel() {
    if (!runId) return;
    await perform(async () => {
      setEvents(await api.cancel(runId));
      setNotice("取消请求已写入事件流。");
    });
  }

  async function steer() {
    if (!runId || !steering.trim()) return;
    await perform(async () => {
      const event = await api.steer(runId, steering.trim());
      setEvents((current) => [...current, event]);
      setSteering("");
      setNotice("纠偏会在下一安全点应用。");
    });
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
          <span className="eyebrow">MY AGENT / PHASE 2</span>
          <h1>透明运行工作台</h1>
        </div>
        <div className={`connection ${protocol ? "online" : ""}`}>
          <span /> {protocol ? `API ${protocol.api_version} · Event ${protocol.event_schema_version}` : "未连接"}
        </div>
      </header>

      <main className="layout">
        <aside className="sidebar panel">
          <section>
            <label htmlFor="token">访问令牌</label>
            <div className="row">
              <input
                id="token"
                type="password"
                autoComplete="off"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                placeholder="本机匿名模式可留空"
              />
              <button onClick={connect}>连接</button>
            </div>
            <p className="hint">令牌只保存在当前页面内存，不写入浏览器存储。</p>
          </section>

          <section>
            <label htmlFor="new-project">项目</label>
            <form className="row" onSubmit={createProject}>
              <input
                id="new-project"
                value={newProjectName}
                onChange={(event) => setNewProjectName(event.target.value)}
                placeholder="新项目名称"
              />
              <button type="submit" className="secondary">创建</button>
            </form>
            <div className="project-list">
              {projects.map((project) => (
                <button
                  key={project.project_id}
                  className={`project-option ${selectedProject?.project_id === project.project_id ? "selected" : ""}`}
                  onClick={() => selectProject(project)}
                >
                  <strong>{project.name}</strong>
                  <span>{project.attachments.length} 个附件</span>
                </button>
              ))}
            </div>
            {selectedProject && (
              <div className="project-settings">
                <label htmlFor="project-instructions">项目指令</label>
                <textarea
                  id="project-instructions"
                  rows={4}
                  value={projectInstructions}
                  onChange={(event) => setProjectInstructions(event.target.value)}
                  placeholder="只对这个项目生效"
                />
                <button className="ghost" onClick={saveProjectInstructions}>保存指令</button>
              </div>
            )}
          </section>

          <section>
            <label htmlFor="search">搜索历史会话</label>
            <form className="row" onSubmit={search}>
              <input id="search" value={query} onChange={(event) => setQuery(event.target.value)} />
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
            <span>Project</span>
            <code>{selectedProject?.name ?? "—"}</code>
            <span>Conversation</span>
            <code>{conversation ?? "—"}</code>
            <span>Current run</span>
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
            <Metric label="事件" value={String(events.length)} />
            <Metric label="Token" value={String(stats.tokens)} />
            <Metric label="估算成本" value={`$${stats.cost.toFixed(6)}`} />
            <Metric label="本轮延迟" value={stats.duration} />
            <Metric label="Run P50" value={formatLatency(runLatency?.p50_ms)} />
            <Metric label="Run P95" value={formatLatency(runLatency?.p95_ms)} />
          </div>

          {approval && (
            <section className="approval panel" aria-label="待审批动作">
              <div>
                <span className="eyebrow">{approval.riskLevel} · {approval.stage}</span>
                <h2>{approval.preview.summary}</h2>
                {approval.preview.diff && <pre className="diff">{approval.preview.diff}</pre>}
                <details><summary>动作详情</summary><pre>{JSON.stringify(approval.preview.details, null, 2)}</pre></details>
              </div>
              <div className="approval-actions">
                <button className="danger" onClick={() => decide("deny")}>拒绝</button>
                <button onClick={() => decide("approve")}>批准</button>
              </div>
            </section>
          )}

          <section className="timeline panel">
            <div className="section-title">
              <div><span className="eyebrow">APPEND-ONLY</span><h2>运行时间线</h2></div>
              {conversation && <button className="ghost" onClick={() => loadConversation(conversation)}>从事实源刷新</button>}
            </div>
            <div className="event-list">
              {events.length === 0 && <div className="empty">事件会按发生顺序出现在这里。</div>}
              {events.map((event) => <EventCard key={event.id} event={event} />)}
            </div>
          </section>

          <section className="traces panel" aria-label="Trace 时间线">
            <div className="section-title">
              <div><span className="eyebrow">REDACTED OTEL</span><h2>Trace 时间线</h2></div>
              <button className="ghost" onClick={() => perform(refreshObservability)}>刷新 Trace</button>
            </div>
            <div className="trace-list">
              {!traceSnapshot?.spans.length && <div className="empty">安全 Span 会在运行结束后出现在这里。</div>}
              {traceSnapshot?.spans.map((span) => (
                <article className={`trace trace-${span.status}`} key={span.span_id}>
                  <div>
                    <strong>{span.name}</strong>
                    <span>{span.duration_ms.toFixed(1)} ms</span>
                  </div>
                  <small>
                    trace {span.trace_id.slice(0, 12)} · span {span.span_id.slice(0, 8)}
                    {span.parent_span_id ? ` · parent ${span.parent_span_id.slice(0, 8)}` : ""}
                  </small>
                </article>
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

          <form className="composer panel" onSubmit={send}>
            <textarea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              placeholder={conversation ? "继续这段会话…" : "交给 Agent 一个任务…"}
              rows={3}
            />
            <div className="composer-footer">
              <span>{notice}</span>
              <div className="row">
                {busy && runId && <button type="button" className="danger" onClick={cancel}>取消</button>}
                <button type="submit" disabled={busy || !input.trim()}>{busy ? "运行中" : conversation ? "继续" : "开始"}</button>
              </div>
            </div>
          </form>

          {busy && runId && (
            <div className="steering panel">
              <input value={steering} onChange={(event) => setSteering(event.target.value)} placeholder="下一安全点纠偏" />
              <button className="secondary" onClick={steer} disabled={!steering.trim()}>发送纠偏</button>
            </div>
          )}
        </section>

        <aside className="artifacts panel">
          <div className="section-title">
            <div><span className="eyebrow">PROJECT INPUTS</span><h2>项目附件</h2></div>
          </div>
          {!selectedProject && <div className="empty">选择项目后可上传任务材料。</div>}
          {selectedProject && (
            <label className="upload-control">
              上传附件
              <input type="file" aria-label="上传附件" onChange={uploadAttachment} />
            </label>
          )}
          {selectedProject?.attachments.map((attachment) => (
            <article className="artifact" key={attachment.attachment_id}>
              <strong>{attachment.filename}</strong>
              <span>{attachment.media_type} · {formatBytes(attachment.total_bytes)}</span>
              <code>{attachment.relative_path}</code>
              <div className="row">
                <button className="ghost" onClick={() => perform(async () => {
                  await api.downloadAttachment(selectedProject.project_id, attachment);
                })}>下载</button>
                <button className="danger" onClick={() => removeAttachment(attachment)}>删除</button>
              </div>
            </article>
          ))}
          <div className="artifact-divider" />
          <div className="section-title"><div><span className="eyebrow">TRACEABLE WEB</span><h2>来源</h2></div></div>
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
                  <pre>{selectedArtifact.content}</pre>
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

function summarize(events: AgentEvent[]) {
  let tokens = 0;
  let cost = 0;
  for (const event of events) {
    if (event.type !== "model.completed") continue;
    const usage = event.payload.usage;
    if (usage && typeof usage === "object") {
      tokens += numberValue((usage as Record<string, unknown>).total_tokens) ?? 0;
    }
    const parsedCost = Number(event.payload.estimated_cost_usd ?? 0);
    if (Number.isFinite(parsedCost)) cost += parsedCost;
  }
  const last = events.at(-1);
  const status = last?.type.startsWith("run.") ? last.type.slice(4) : events.length ? "running" : "idle";
  const started = events.find((event) => event.type === "run.started");
  const durationMs = started && last ? Date.parse(last.occurred_at) - Date.parse(started.occurred_at) : 0;
  return { tokens, cost, status, duration: durationMs > 0 ? `${durationMs} ms` : "—" };
}

function formatBytes(value: number): string {
  return value < 1024 ? `${value} B` : `${(value / 1024).toFixed(1)} KiB`;
}

function formatLatency(value: number | undefined): string {
  return value === undefined ? "—" : `${value.toFixed(1)} ms`;
}

export default App;
