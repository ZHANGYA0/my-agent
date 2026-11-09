const statusNames: Record<string, string> = {
  completed: "已完成", failed: "失败", paused: "已暂停", unfinished: "未结束", cancelled: "已取消", running: "执行中",
};

export function StatusBadge({ status }: { status: string }) {
  return <span className={`record-status status-${status}`} title={status}>{statusNames[status] ?? status}</span>;
}

export function recordTime(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}
