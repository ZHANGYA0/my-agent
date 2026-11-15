import { useEffect, useRef, useState } from "react";
import { AgentApi } from "./api";
import { JsonView } from "./JsonView";

export interface ApiExchange {
  id: string;
  position: number;
  started_at: string;
  provider: string;
  method: string;
  url: string;
  state: string;
  purpose?: string;
  conversation_id?: string;
  run_id?: string;
  model_call_id?: string;
  tool_call_id?: string;
  gateway_attempt?: number;
  status_code: number | null;
  elapsed_seconds: number | null;
  request_bytes: number;
  response_bytes: number;
  response_complete: boolean;
  capture_error: string | null;
}

export interface ExchangePage {
  items: ApiExchange[];
  has_more: boolean;
  next_after: number | null;
  capture_errors_in_process: number;
  last_capture_error_type: string | null;
}

export interface BodyPage {
  content: string;
  content_base64: string;
  offset_bytes: number;
  returned_bytes: number;
  total_bytes: number;
  next_offset_bytes: number | null;
  has_more: boolean;
  chunks: Array<{ sequence: number; received_at: string; offset_bytes: number; bytes: number }>;
}

export function ApiExchanges({ api, conversation }: { api: AgentApi; conversation: string | null }) {
  const [all, setAll] = useState(false);
  const [page, setPage] = useState<ExchangePage | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<ApiExchange | null>(null);
  const [body, setBody] = useState<BodyPage | null>(null);
  const [direction, setDirection] = useState<"request" | "response">("request");
  const [reading, setReading] = useState(false);
  const [showBody, setShowBody] = useState(false);
  const scope = useRef(0);
  const readSequence = useRef(0);

  async function refresh(after = 0) {
    const version = scope.current;
    setLoading(true);
    try {
      const next = await api.apiExchanges(all ? undefined : conversation ?? undefined, after);
      if (version !== scope.current) return;
      setPage(previous => after && previous ? { ...next, items: [...previous.items, ...next.items] } : next);
      setError("");
    } catch (reason) {
      if (version === scope.current) setError(reason instanceof Error ? reason.message : "读取 API 记录失败");
    } finally { if (version === scope.current) setLoading(false); }
  }

  useEffect(() => {
    scope.current++; readSequence.current++;
    setSelected(null); setBody(null); setPage(null); setLoading(false); setReading(false); setShowBody(false); setError("");
    return () => { scope.current++; readSequence.current++; };
  }, [conversation, all, api]);

  async function read(item: ApiExchange, side: "request" | "response", offset = 0) {
    const sequence = ++readSequence.current;
    setSelected(item); setDirection(side); setBody(null); setReading(true); setShowBody(true);
    try {
      const next = await api.apiExchangeBody(item.id, side, offset);
      if (sequence === readSequence.current) { setBody(next); setError(""); }
    } catch (reason) {
      if (sequence === readSequence.current) setError(reason instanceof Error ? reason.message : "读取正文失败");
    } finally { if (sequence === readSequence.current) setReading(false); }
  }

  return <section className="panel api-exchanges" aria-label="实际 API 收发记录">
    <div className="section-title">
      <h2>实际 API 收发记录</h2>
      <label className="api-scope"><input type="checkbox" checked={all} onChange={event => setAll(event.target.checked)} />
        查看所有会话与评测任务的 API 记录</label>
      <button className="ghost" disabled={loading} onClick={() => void refresh()}>加载 / 刷新 API 记录</button>
    </div>
    <p className="hint">记录实际 HTTP 尝试，包含 SDK 重试和失败前已收到的内容；认证凭据已剔除，正文仍可能敏感。
      started 或 closed_early 不代表完整响应；历史运行未采集的收发不能补造。</p>
    {error && <p role="alert">{error}</p>}
    {!!page?.capture_errors_in_process && <p role="alert">记录故障 {page.capture_errors_in_process} 次：
      {page.last_capture_error_type}。不可视为完整留存。</p>}
    {page && page.items.length === 0 && <p>没有已采集的实际 API 请求。</p>}
    <div className={`api-exchange-layout ${showBody ? "show-api-body" : ""}`}>
    <div className="api-exchange-list" aria-label="API 请求列表">
    {page?.items.map(item => <article className={`api-exchange ${selected?.id === item.id ? "selected" : ""}`} key={item.id}>
      <p><strong>{item.provider} · {item.purpose ?? "unscoped"}</strong> · {item.state}
        {item.status_code !== null && ` · HTTP ${item.status_code}`}
        {item.elapsed_seconds !== null && ` · ${item.elapsed_seconds.toFixed(2)} 秒`}
        {item.gateway_attempt && ` · 网关尝试 ${item.gateway_attempt}`}</p>
      <p><code>{item.method} {item.url}</code></p>
      <small>{item.started_at} · exchange {item.id} · conversation {item.conversation_id ?? "未关联"}</small>
      {(!item.response_complete || item.capture_error) && <p className="hint">响应未完整收到或记录异常：
        {item.capture_error ?? item.state}</p>}
      <div className="artifact-actions">
        <button onClick={() => void read(item, "request")}>查看发送内容（{item.request_bytes} B）</button>
        <button onClick={() => void read(item, "response")}>查看返回内容（{item.response_bytes} B）</button>
      </div>
    </article>)}
    {page?.has_more && <button disabled={loading} onClick={() => void refresh(page.next_after ?? 0)}>加载更多 API 请求</button>}
    </div>
    <div className="api-exchange-inspector" aria-label="API 正文详情">
    {selected && <button className="ghost api-mobile-list-toggle" onClick={() => setShowBody(false)}>← API 请求列表</button>}
    {!selected && <p className="empty">选择左侧请求的发送或返回内容，在这里查看正文。</p>}
    {reading && <p role="status">正在读取正文…</p>}
    {selected && body && <section className="preview">
      <div className="section-title"><strong>{direction === "request" ? "实际发送正文" : "实际返回正文"}</strong>
        <button className="ghost" onClick={() => { readSequence.current++; setSelected(null); setBody(null); setShowBody(false); }}>关闭正文</button></div>
      <p>exchange {selected.id} · 字节 {body.offset_bytes}–{body.offset_bytes + body.returned_bytes}
        / {body.total_bytes}。{body.has_more ? "这里只显示一段，归档没有因页面分页被截断。" : "已到已保存正文末尾。"}</p>
      <pre className="api-body">{body.content || "（没有正文）"}</pre>
      <div className="api-body-actions">
      <button onClick={() => void read(selected, direction, 0)}>从头读取</button>
      {body.has_more && <button onClick={() => void read(selected, direction, body.next_offset_bytes ?? 0)}>读取下一段正文</button>}
      <button onClick={() => void api.downloadApiExchange(selected.id, direction).catch(reason => setError(String(reason)))}>下载已保存的完整正文</button>
      </div>
      <details><summary>HTTP 元信息与关联 ID</summary><JsonView value={selected} /></details>
      <details><summary>本段流式接收时间</summary><JsonView value={body.chunks} /></details>
      <details><summary>本段原始字节（Base64，可核验跨页 UTF-8 边界）</summary><pre>{body.content_base64}</pre></details>
    </section>}
    </div>
    </div>
  </section>;
}
