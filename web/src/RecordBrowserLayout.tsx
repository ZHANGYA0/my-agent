import { useState, type ReactNode } from "react";

export interface RecordBrowserChrome {
  navigation?: ReactNode;
  utilities?: ReactNode;
  sidebarCollapsed?: boolean;
  onSidebarToggle?: () => void;
}

export function RecordBrowserLayout({ title, navigation, utilities, filters, children,
  sidebarCollapsed, onSidebarToggle, className = "" }: RecordBrowserChrome & {
  title: string; filters: ReactNode; children: ReactNode; className?: string;
}) {
  const [localCollapsed, setLocalCollapsed] = useState(false);
  const collapsed = sidebarCollapsed ?? localCollapsed;
  const toggle = onSidebarToggle ?? (() => setLocalCollapsed(!collapsed));
  return <div className={`record-browser-layout ${collapsed ? "sidebar-collapsed" : ""} ${className}`}
    onKeyDown={event => { if (event.key === "Escape" && !collapsed) toggle(); }}>
    {!collapsed && <button className="record-sidebar-scrim" aria-label="关闭导航与筛选" onClick={toggle} />}
    <aside className="record-sidebar" aria-label="记录导航与筛选">
      <header className="record-sidebar-heading">
        <strong>观测记录</strong>
        <button className="ghost sidebar-toggle" aria-label={collapsed ? "展开导航与筛选" : "收起导航与筛选"}
          aria-expanded={!collapsed} onClick={toggle}>
          <svg aria-hidden="true" viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.5">
            <rect x="2" y="3" width="16" height="14" rx="2" /><path d="M7 3v14" />
          </svg>
        </button>
      </header>
      <div className="record-sidebar-content" hidden={collapsed}>
        {navigation && <nav className="record-kind" aria-label="记录类型">{navigation}</nav>}
        <section className="record-filters" aria-label="记录筛选"><h3>筛选</h3>{filters}</section>
        {utilities}
      </div>
    </aside>
    <section className="conversation-browser record-main" aria-label={`${title}列表区`}>
      <header className="records-page-heading"><h2>{title}</h2><span className="readonly-badge">只读观测 · 不重新执行任务</span></header>
      {children}
    </section>
  </div>;
}
