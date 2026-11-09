import { useEffect, useState, type ReactNode } from "react";
import { AgentApi } from "./api";
import type { AgentEvent } from "./protocol";
import { buildExecutionPipeline, type PipelineStage } from "./executionPipeline";
import { JsonView } from "./JsonView";

export function GaiaStageDetail({ api, attempt, events, stage, restricted, render }: {
  api: AgentApi; attempt: string; events: AgentEvent[]; stage: PipelineStage;
  restricted: boolean; render: (stage: PipelineStage) => ReactNode;
}) {
  const [loaded, setLoaded] = useState<PipelineStage | null>(null);
  const [raw, setRaw] = useState<AgentEvent[]>([]);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    setLoaded(null); setRaw([]); setError("");
    const contextStarts = stage.body.kind === "llm_request" && !stage.body.recorded
      ? events.filter(event => event.run_id === stage.events[0]?.run_id && event.type === "run.started") : [];
    const deferred = [...new Map([...stage.events, ...contextStarts]
      .filter(event => event.archive_payload_deferred).map(event => [event.id, event])).values()];
    if (!deferred.length) { setLoaded(stage); return; }
    void Promise.all(deferred.map(event => api.gaiaEvent(attempt, event.id, restricted))).then(full => {
      if (!active) return;
      const replacements = new Map(full.map(event => [event.id, event]));
      const merged = events.map(event => replacements.get(event.id) ?? event);
      const stages = buildExecutionPipeline(merged).flatMap(run => [
        ...run.preTurnStages, ...run.turns.flatMap(turn => turn.stages), ...run.orphanStages, ...run.terminalStages,
      ]);
      setLoaded(stages.find(item => item.id === stage.id) ?? null); setRaw(full);
    }).catch(reason => { if (active) setError(String(reason)); });
    return () => { active = false; };
  }, [api, attempt, events, stage, restricted, retry]);
  if (error) return <div role="alert">完整正文读取失败：{error}
    <button onClick={() => setRetry(retry + 1)}>重试读取正文</button></div>;
  if (loaded) return <>
    {loaded.body.kind === "llm_request" && !loaded.body.recorded && <p className="hint">
      此历史调用未保存完整请求快照。下面的重建内容不等同于实际网络请求；无法补造当时未采集的数据。
    </p>}
    {render(loaded)}
  </>;
  if (raw.length) return <><p className="hint">此历史步骤无法结构化重建，以下为完整原事件。</p><JsonView value={raw} /></>;
  return <p role="status">正在从原事件库读取该步骤的完整正文…</p>;
}
