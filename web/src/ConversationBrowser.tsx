import { useState } from "react";
import type { ConversationSummary } from "./protocol";
import { StatusBadge } from "./recordPresentation";
import { RecordPagination, useRecordPagination } from "./RecordPagination";
import { RecordBrowserLayout, type RecordBrowserChrome } from "./RecordBrowserLayout";

export function ConversationBrowser({ items, selected, onSelect, scopeHint, onRefresh, refreshDisabled, ...chrome }: RecordBrowserChrome & {
  items: ConversationSummary[];
  selected: string | null;
  onSelect: (id: string) => void;
  scopeHint?: string; onRefresh?: () => void; refreshDisabled?: boolean;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const needle = query.trim().toLowerCase();
  const filtered = items.filter(item => (status === "all" || item.status === status)
    && `${item.preview} ${item.workspace_path} ${item.workspace_root ?? ""} ${item.model} ${item.conversation_id}`.toLowerCase().includes(needle));
  const pagination = useRecordPagination(filtered.length);
  const visible = filtered.slice(pagination.offset, pagination.offset + pagination.limit);
  return <RecordBrowserLayout title="普通会话" {...chrome} filters={
    <label>执行状态<select aria-label="会话状态" value={status} onChange={event => { setStatus(event.target.value); pagination.setPage(0); }}>
        <option value="all">全部状态</option>
        {[...new Set(items.map(item => item.status))].sort().map(value => <option key={value}>{value}</option>)}
      </select></label>}>
    <div className="conversation-controls"><input aria-label="筛选会话" placeholder="按题目、目录、模型或 ID 筛选" value={query} onChange={event => { setQuery(event.target.value); pagination.setPage(0); }} /></div>
    <div className="section-heading"><small>{filtered.length} / {items.length} 个已加载会话
      {scopeHint && <> · <span>{scopeHint}</span></>}</small>
      {onRefresh && <button className="ghost" disabled={refreshDisabled} onClick={onRefresh}>刷新</button>}</div>
    <div className="conversation-list" aria-label="会话列表" ref={pagination.listRef} style={pagination.listStyle}>
      <table className="records-table"><thead><tr><th scope="col">任务 / 输入</th><th scope="col">执行状态</th>
        <th scope="col">模型</th><th scope="col">工作区</th><th scope="col">消息数</th></tr></thead><tbody>
      {visible.map(item => <tr key={item.conversation_id} className={selected === item.conversation_id ? "selected" : ""}>
        <td className="record-question" data-label="任务 / 输入"><button className="record-open" title={item.preview}
          aria-pressed={selected === item.conversation_id} onClick={() => onSelect(item.conversation_id)}>
          <strong>{item.preview || item.conversation_id.slice(0, 8)}</strong><code>{item.conversation_id}</code></button></td>
        <td data-label="执行状态"><StatusBadge status={item.status} /></td>
        <td data-label="模型">{item.model}</td>
        <td data-label="工作区"><span className="record-batch" title={item.workspace_path}>{item.workspace_root ?? item.workspace_path}</span></td>
        <td data-label="消息数">{item.message_count}</td>
      </tr>)}
      </tbody></table>
      {!filtered.length && <p className="empty">{items.length ? "没有符合条件的会话。" : "系统数据库里还没有会话。"}</p>}
    </div>
    <RecordPagination total={filtered.length} {...pagination} onPage={pagination.setPage} onSize={pagination.setSize} />
  </RecordBrowserLayout>;
}
