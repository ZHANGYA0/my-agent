import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import type { PipelineStage, RunPipeline } from "./executionPipeline";
import { ValueView } from "./JsonView";

const PAGE_SIZE = 50;

/** Event ranges are not network spans. A single timestamp has no measured duration. */
export function stageTiming(stage: PipelineStage, run: RunPipeline) {
  const start = Date.parse(stage.occurredAt);
  const origin = Date.parse(run.startedAt);
  const times = stage.events.map(event => Date.parse(event.occurred_at)).filter(Number.isFinite);
  return {
    offset: Number.isFinite(start) && Number.isFinite(origin) ? Math.max(0, start - origin) : null,
    duration: times.length > 1 ? Math.max(...times) - Math.min(...times) : null,
  };
}

function elapsed(ms: number | null) {
  if (ms === null) return "未记录";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60000)}m ${Math.round(ms % 60000 / 1000)}s`;
}

export function ExecutionExplorer({ runs, renderStage }: {
  runs: RunPipeline[];
  renderStage: (stage: PipelineStage) => ReactNode;
}) {
  const [runId, setRunId] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [page, setPage] = useState(0);
  const [showInspector, setShowInspector] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [mode, setMode] = useState("tree");
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (listRef.current) listRef.current.scrollTop = 0; }, [runId, page, query, filter]);
  const run = runs.find(item => item.runId === runId) ?? runs[0];
  if (!run) return <div className="empty explorer-empty">选择会话后，在这里查看执行步骤。</div>;

  const stages = [
    ...run.preTurnStages,
    ...run.turns.flatMap(turn => turn.stages),
    ...run.orphanStages,
    ...run.terminalStages,
  ].sort((left, right) => left.sequence - right.sequence);
  const turnNumbers = new Map(run.turns.flatMap(turn => turn.stages.map(stage => [stage.id, turn.turnNumber] as const)));
  const needle = query.trim().toLowerCase();
  const filtered = stages.filter(stage => (
    (filter === "all" || (filter === "errors" ? stage.status === "error" || stage.status === "paused" : stage.category === filter))
    && `${stage.label} ${stage.subtitle} ${stage.sequence} ${turnNumbers.get(stage.id) ?? ""}`.toLowerCase().includes(needle)
  ));
  const currentPage = Math.min(page, Math.max(0, Math.ceil(filtered.length / PAGE_SIZE) - 1));
  const visible = filtered.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE);
  const selected = filtered.find(stage => stage.id === selectedId);
  const selectedIndex = selected ? filtered.indexOf(selected) : -1;
  const groupKey = (stage: PipelineStage) => turnNumbers.has(stage.id) ? `Turn ${turnNumbers.get(stage.id)}`
    : run.terminalStages.includes(stage) ? "结束状态" : "运行事件";
  const groups: Array<[string, PipelineStage[]]> = [];
  for (const stage of visible) {
    const key = groupKey(stage);
    const previous = groups.at(-1);
    if (previous?.[0] === key) previous[1].push(stage);
    else groups.push([key, [stage]]);
  }
  const runEnd = run.endedAt ? Date.parse(run.endedAt) : NaN;
  const runStart = Date.parse(run.startedAt);
  const timelineExtent = Math.max(1, Number.isFinite(runEnd) && Number.isFinite(runStart) ? runEnd - runStart : 0,
    ...stages.map(stage => { const t = stageTiming(stage, run); return (t.offset ?? 0) + (t.duration ?? 0); }));

  function moveSelection(index: number) {
    const target = filtered[index];
    if (!target) return;
    setSelectedId(target.id);
    setCollapsed(current => { const next = new Set(current); next.delete(`${run.runId}:${groupKey(target)}`); return next; });
    setShowInspector(true);
    setPage(Math.floor(index / PAGE_SIZE));
  }

  return <div className="execution-explorer">
    <div className="explorer-modebar">
      <nav className="segmented-control" aria-label="执行结构视图">
        <button className={mode === "tree" ? "active" : ""} aria-pressed={mode === "tree"} onClick={() => setMode("tree")}>执行树</button>
        <button className={mode === "timeline" ? "active" : ""} aria-pressed={mode === "timeline"} onClick={() => setMode("timeline")}>事件时间轴</button>
      </nav>
      <small>{mode === "tree" ? "按模型轮次分组 · 选中节点查看完整内容" : "按已保存事件时间排列 · 事件跨度不等于网络请求耗时"}</small>
    </div>
    <div className={`explorer-toolbar ${filtersOpen ? "show-filters" : ""}`}>
      <label>运行
        <select aria-label="选择运行" value={run.runId} onChange={event => {
          setRunId(event.target.value); setSelectedId(null); setPage(0);
        }}>
          {runs.map(item => <option key={item.runId} value={item.runId}>
            Run {item.index} · {item.status} · {item.input.slice(0, 60) || item.runId.slice(0, 8)}
          </option>)}
        </select>
      </label>
      <button className="ghost mobile-filter-toggle" aria-expanded={filtersOpen} onClick={() => setFiltersOpen(!filtersOpen)}>
        {filtersOpen ? "收起筛选" : "筛选步骤"}
      </button>
      <label>步骤筛选
        <select aria-label="步骤筛选" value={filter} onChange={event => { setFilter(event.target.value); setPage(0); }}>
          <option value="all">全部步骤</option><option value="errors">错误 / 暂停</option>
          <option value="llm">模型调用</option><option value="tool">工具调用</option>
          <option value="context">上下文</option><option value="terminal">结束状态</option>
        </select>
      </label>
      <label className="step-search">查找步骤
        <input aria-label="查找步骤" placeholder="工具名、步骤名、轮次或序号" value={query}
          onChange={event => { setQuery(event.target.value); setPage(0); }} />
      </label>
    </div>
    <div className={`explorer-columns ${showInspector ? "show-inspector" : ""}`}>
      <section className="step-browser" aria-label="执行步骤列表">
        <div className="step-list-heading"><strong>{filtered.length} / {stages.length} 个步骤</strong>
          <button className="ghost" onClick={() => { setSelectedId(null); setShowInspector(true); }}>运行概览</button></div>
        <div className={`step-list ${mode === "timeline" ? "timeline-list" : "tree-list"}`} ref={listRef}>
          {groups.map(([group, groupStages], groupIndex) => <Fragment key={`${group}-${groupIndex}`}>
            <button className="step-group-heading" aria-expanded={!collapsed.has(`${run.runId}:${group}`)} onClick={() => setCollapsed(current => {
              const next = new Set(current); const key = `${run.runId}:${group}`;
              if (next.has(key)) next.delete(key); else next.add(key); return next;
            })}><span>{collapsed.has(`${run.runId}:${group}`) ? "▸" : "▾"} {group}</span><small>本页 {groupStages.length} 个阶段</small></button>
          {!collapsed.has(`${run.runId}:${group}`) && groupStages.map(stage => <button key={stage.id}
            className={`step-row ${selected?.id === stage.id ? "selected" : ""} step-${stage.status}`}
            aria-label={`${stage.label} · ${stage.subtitle} · #${stage.sequence}`}
            aria-pressed={selected?.id === stage.id} onClick={() => { setSelectedId(stage.id); setShowInspector(true); setFiltersOpen(false); }}>
            <span className="step-row-meta"><span>#{stage.sequence} {turnNumbers.has(stage.id) ? `· Turn ${turnNumbers.get(stage.id)}` : ""}</span>
              <span>{stage.status}</span>
              <span className="step-timing">+{elapsed(stageTiming(stage, run).offset)}
                {stageTiming(stage, run).duration !== null && ` · 事件跨度 ${elapsed(stageTiming(stage, run).duration)}`}</span></span>
            <span className="step-description"><strong>{stage.label}</strong><span className="step-subtitle" title={stage.subtitle}>{stage.subtitle}</span></span>
            {mode === "timeline" && <span className="event-track" aria-hidden="true"><span style={{
              left: `${Math.min(99, (stageTiming(stage, run).offset ?? 0) / timelineExtent * 100)}%`,
              width: `${Math.max(.7, Math.min(100, (stageTiming(stage, run).duration ?? 0) / timelineExtent * 100))}%`,
            }} /></span>}
          </button>)}</Fragment>)}
          {!filtered.length && <p className="empty">没有符合筛选条件的步骤。</p>}
        </div>
        <div className="pager">
          <button className="ghost" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一页步骤</button>
          <small>{currentPage + 1} / {Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))}</small>
          <button className="ghost" disabled={(currentPage + 1) * PAGE_SIZE >= filtered.length} onClick={() => setPage(currentPage + 1)}>下一页步骤</button>
        </div>
      </section>
      <section className="step-inspector" aria-label="步骤详情">
        <header className="inspector-heading"><strong>{selected ? `步骤 #${selected.sequence}` : `Run ${run.index} 概览`}</strong>
          <button className="ghost mobile-steps-toggle" onClick={() => setShowInspector(false)}>步骤列表</button>
          {selected && <div className="row">
            <button className="ghost" disabled={selectedIndex <= 0} onClick={() => moveSelection(selectedIndex - 1)}>上一步</button>
            <button className="ghost" disabled={selectedIndex >= filtered.length - 1} onClick={() => moveSelection(selectedIndex + 1)}>下一步</button>
          </div>}
        </header>
        <div className="inspector-content" key={selected?.id ?? run.runId}>
          {selected ? renderStage(selected) : <>
            <p className="hint">点击左侧步骤查看正文。每次只展示一个步骤，不会展开整段历史。</p>
            <div className="run-summary-meta"><span className={`turn-status status-${run.status}`}>{run.status}</span>
              <span>{run.turns.length} 个模型轮次 · {stages.length} 个阶段</span>
              <span>{run.model} · {run.workspacePath}</span></div>
            <h3>用户输入</h3><div className="bounded-content"><ValueView value={run.input} /></div>
            <h3>最终输出</h3><div className="bounded-content"><ValueView value={run.output ?? (
              run.terminalStages.some(stage => stage.events.some(event => event.archive_payload_deferred))
                ? "完整输出按需加载，请选择 Run 结束步骤。" : "尚无最终输出"
            )} /></div>
            <details><summary>运行标识与时间</summary><p className="hint">{run.runId}</p>
              <p className="hint">{run.startedAt} → {run.endedAt ?? "未结束"}</p></details>
          </>}
        </div>
      </section>
    </div>
  </div>;
}
