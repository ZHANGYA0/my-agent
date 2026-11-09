import { useEffect, useRef, useState } from "react";

export function recordPageCapacity(height: number, header: number, row: number) {
  if (!Number.isFinite(height) || height <= 0 || !Number.isFinite(row) || row <= 0) return 10;
  return Math.max(1, Math.min(100, Math.floor((height - header - 2) / row)));
}

export function recordAvailableHeight(bottom: number, top: number, reserved: number) {
  return Math.max(1, Math.floor(bottom - top - reserved));
}

/** Hidden lists keep their page size so returning from details preserves the page. */
export function useRecordPagination(total: number) {
  const listRef = useRef<HTMLDivElement>(null);
  const [state, setState] = useState({ requested: "auto", capacity: 10, page: 0, available: undefined as number | undefined });
  const limit = state.requested === "auto" ? state.capacity : Number(state.requested);
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.min(state.page, pages - 1);
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    function measure() {
      if (!list || list.clientHeight <= 0) return;
      const viewport = list.closest<HTMLElement>(".workbench");
      const records = list.closest<HTMLElement>(".records-page");
      const footer = list.nextElementSibling as HTMLElement | null;
      const allUtilities = records?.querySelector<HTMLElement>(".record-utilities");
      const utilities = allUtilities?.closest(".record-sidebar") ? null : allUtilities;
      const pixels = (value: string | undefined) => Number.parseFloat(value ?? "") || 0;
      // Measure available viewport space, not the table's content height. Otherwise
      // a short last page shrinks capacity and starts another pagination request.
      const availableSpace = viewport && records && viewport.clientHeight > 0
        ? recordAvailableHeight(viewport.getBoundingClientRect().bottom, list.getBoundingClientRect().top,
          pixels(getComputedStyle(viewport).paddingBottom) + pixels(getComputedStyle(records).paddingBottom)
          + (footer?.getBoundingClientRect().height ?? 0) + pixels(getComputedStyle(list.parentElement!).rowGap)
          + (utilities?.getBoundingClientRect().height ?? 0) + pixels(utilities && getComputedStyle(utilities).marginTop || undefined))
        : undefined;
      const header = list.querySelector("thead")?.getBoundingClientRect().height ?? 0;
      const row = Number.parseFloat(getComputedStyle(list).getPropertyValue("--record-row-height")) || 44;
      // If controls exceed a tiny viewport, keep one complete row accessible and
      // let the outer workbench scroll instead of collapsing the list to 1px.
      const available = availableSpace === undefined ? undefined : Math.max(header + row + 2, availableSpace);
      const capacity = recordPageCapacity(available ?? list.clientHeight, header, row);
      setState(current => current.capacity === capacity && current.available === available ? current : {
        ...current, capacity, available,
        page: current.requested === "auto" && current.capacity !== capacity ? 0 : current.page,
      });
    }
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(list);
    for (const element of [list.closest(".workbench"), list.nextElementSibling,
      list.closest(".records-page")?.querySelector(".record-utilities"), ...Array.from(list.parentElement?.children ?? [])]) {
      if (element) observer?.observe(element);
    }
    window.addEventListener("resize", measure);
    return () => { observer?.disconnect(); window.removeEventListener("resize", measure); };
  }, []);
  useEffect(() => { if (listRef.current) listRef.current.scrollTop = 0; }, [page, limit]);
  return {
    listRef, listStyle: { maxHeight: state.available }, limit, page, offset: page * limit, requested: state.requested, capacity: state.capacity,
    setPage: (next: number) => setState(current => ({ ...current, page: Math.max(0, next) })),
    setSize: (requested: string) => setState(current => ({ ...current, requested, page: 0 })),
  };
}

export function RecordPagination({ total, page, limit, requested, capacity = limit, loading = false, onPage, onSize }: {
  total: number; page: number; limit: number; requested: string; capacity?: number; loading?: boolean;
  onPage: (page: number) => void; onSize: (size: string) => void;
}) {
  const [jump, setJump] = useState("");
  const pages = Math.max(1, Math.ceil(total / limit));
  const numbers = [...new Set([0, page - 1, page, page + 1, pages - 1])]
    .filter(value => value >= 0 && value < pages).sort((a, b) => a - b);
  return <nav className="record-pagination" aria-label="记录分页">
    <span className="record-range">共 {total} 条 · {total ? page * limit + 1 : 0}–{Math.min(total, (page + 1) * limit)} 条</span>
    <label className="page-size">每页<select aria-label="每页记录数" value={requested} disabled={loading} onChange={e => onSize(e.target.value)}>
      <option value="auto">适应窗口（{capacity} 条）</option>{[10, 20, 50].map(size => <option value={size} key={size}>{size} 条</option>)}
    </select></label>
    <div className="record-page-buttons">
      <button className="ghost" disabled={loading || page === 0} onClick={() => onPage(page - 1)}>上一页记录</button>
      {numbers.map((number, index) => <span className="page-number-wrap" key={number}>
        {index > 0 && number > numbers[index - 1] + 1 && <span className="page-ellipsis">…</span>}
        <button className={`page-number ${number === page ? "active" : ""}`} aria-label={`第 ${number + 1} 页记录`}
          aria-current={number === page ? "page" : undefined} disabled={loading} onClick={() => onPage(number)}>{number + 1}</button>
      </span>)}
      <button className="ghost" disabled={loading || page + 1 >= pages} onClick={() => onPage(page + 1)}>下一页记录</button>
    </div>
    <span className="page-position">{loading ? "正在加载…" : `${page + 1} / ${pages}`}</span>
    <form className="page-jump" onSubmit={event => {
      event.preventDefault(); const value = Number(jump);
      if (Number.isInteger(value) && value >= 1 && value <= pages) { onPage(value - 1); setJump(""); }
    }}><input aria-label="跳转记录页码" type="number" min="1" max={pages} value={jump} placeholder="页码" disabled={loading}
        onChange={event => setJump(event.target.value)} /><button className="ghost" disabled={loading || !jump}>跳转</button></form>
  </nav>;
}
