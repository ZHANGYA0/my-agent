import { useEffect, useState } from "react";
import { AgentApi } from "./api";
import type { GaiaPage } from "./gaiaRecords";
import { recordTime, StatusBadge } from "./recordPresentation";
import { RecordPagination, useRecordPagination } from "./RecordPagination";
import { RecordBrowserLayout, type RecordBrowserChrome } from "./RecordBrowserLayout";

export function GaiaBrowser({ api, selected, onSelect, ...chrome }: RecordBrowserChrome & {
  api: AgentApi; selected?: string; onSelect: (id: string) => void;
}) {
  const [page, setPage] = useState<GaiaPage | null>(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [level, setLevel] = useState("");
  const [batch, setBatch] = useState("");
  const [status, setStatus] = useState("");
  const pagination = useRecordPagination(page?.total ?? 0);
  const { offset, limit, setPage: setPageIndex } = pagination;
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setLoading(true); setError("");
    const params = new URLSearchParams({ query: search, offset: String(offset), limit: String(limit) });
    if (level) params.set("level", level);
    if (batch) params.set("batch", batch);
    if (status) params.set("status", status);
    void api.gaiaAttempts(params).then(result => { if (active) setPage(result); })
      .catch(reason => { if (active) { setPage(null); setError(String(reason)); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [api, search, level, batch, status, offset, limit, revision]);
  return <RecordBrowserLayout title="GAIA 评测" className="gaia-browser" {...chrome} filters={<>
      <label>级别<select aria-label="GAIA 级别" value={level} onChange={event => { setLevel(event.target.value); setPageIndex(0); }}>
        <option value="">全部级别</option>{[1, 2, 3].map(value => <option key={value} value={value}>L{value}</option>)}
      </select></label>
      <label>执行状态<select aria-label="GAIA 状态" value={status} onChange={event => { setStatus(event.target.value); setPageIndex(0); }}>
        <option value="">全部状态</option>{["completed", "failed", "paused", "unfinished", "cancelled"].map(value => <option key={value}>{value}</option>)}
      </select></label>
    <label>批次<select aria-label="GAIA 批次" title={page?.batches.find(([id]) => id === batch)?.[1] ?? "全部批次"} value={batch} onChange={event => { setBatch(event.target.value); setPageIndex(0); }}>
      <option value="">全部批次</option>{page?.batches.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
    </select></label>
    </>}>
    <form className="row record-search" onSubmit={event => { event.preventDefault(); setSearch(query); setPageIndex(0); }}>
      <input aria-label="搜索 GAIA 记录" placeholder="题目、任务 ID、批次或模型" value={query} onChange={event => setQuery(event.target.value)} />
      <button className="ghost">搜索</button>
    </form>
    <div className="section-heading"><small role={loading ? "status" : undefined}>
      {loading ? page ? "正在加载记录…" : "正在只读扫描历史记录…"
        : page ? `${page.total} 条记录（含复测 / 诊断 / 副本）` : ""}</small>
      <button className="ghost" disabled={loading} onClick={() => setRevision(revision + 1)}>刷新 GAIA 索引</button></div>
    {!!page?.issues.length && <details><summary>有 {page.issues.length} 处记录无法索引</summary>
      {page.issues.map((issue, index) => <p className="hint" key={index}>{issue.source} · {issue.error_type}</p>)}</details>}
    <div className="conversation-list" aria-label="GAIA 测试记录" aria-busy={loading} ref={pagination.listRef} style={pagination.listStyle}>
      <table className="records-table gaia-records-table"><thead><tr>
        <th scope="col">任务 / 输入</th><th scope="col">级别</th><th scope="col">执行状态</th>
        <th scope="col">原始判分</th><th scope="col">模型</th><th scope="col">批次 / 事件</th><th scope="col">记录时间</th>
      </tr></thead><tbody>
      {page?.items.map(item => <tr className={selected === item.attempt_id ? "selected" : ""} key={item.attempt_id}>
        <td className="record-question" data-label="任务 / 输入"><button className="record-open" title={item.question}
          disabled={loading} aria-pressed={selected === item.attempt_id} onClick={() => onSelect(item.attempt_id)}>
          <strong>{item.question || item.task_id}</strong><code>{item.task_id}</code></button></td>
        <td data-label="级别">{item.level ? <span className="level-badge">L{item.level}</span> : "未记录"}</td>
        <td data-label="执行状态"><StatusBadge status={item.status} /></td>
        <td data-label="原始判分"><span className={`score-badge ${item.original_score === true ? "score-pass" : item.original_score === false ? "score-fail" : ""}`}>
          原始判分：{item.original_score === true ? "通过" : item.original_score === false ? "未通过" : "未记录"}</span></td>
        <td data-label="模型"><strong className="record-model">{item.model || "未记录"}</strong><small>{item.provider}</small></td>
        <td data-label="批次 / 事件"><span className="record-batch" title={item.batch}>{item.batch}</span><small>{item.event_count.toLocaleString()} 个事件</small></td>
        <td data-label="记录时间"><time dateTime={item.updated_at}>{recordTime(item.updated_at)}</time></td>
      </tr>)}
      </tbody></table>
      {error && <p role="alert">{error}</p>}
      {page?.total === 0 && <p className="empty">未找到匹配的 GAIA 执行记录。</p>}
    </div>
    <RecordPagination total={page?.total ?? 0} {...pagination} loading={loading} onPage={pagination.setPage} onSize={pagination.setSize} />
  </RecordBrowserLayout>;
}
