import React, { useEffect } from "react";

export type DockStepId = "overview" | "intake" | "blueprint" | "binding" | "delivery" | "runtime";
export type DockTabId = "chat" | "editor" | "runtime";

export interface DockTabItem {
  id: DockTabId;
  label: string;
  badge?: string | number;
  disabled?: boolean;
}

/** 计算各工程步骤切换时的右侧栏默认展开状态。 */
export function resolveStepDockOpen(step: DockStepId, blueprintPref: boolean): boolean {
  if (step === "intake" || step === "runtime") return true;
  if (step === "blueprint") return blueprintPref;
  return false;
}

export interface WorkspaceRightDockProps {
  open: boolean;
  activeTab: DockTabId;
  tabs: DockTabItem[];
  onTabChange: (tab: DockTabId) => void;
  onToggleOpen: () => void;
  railTitle?: string;
  attentionCount?: number;
  children: React.ReactNode;
}

export function WorkspaceRightDock({
  open,
  activeTab,
  tabs,
  onTabChange,
  onToggleOpen,
  railTitle = "对话",
  attentionCount = 0,
  children,
}: WorkspaceRightDockProps) {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "\\") {
        event.preventDefault();
        onToggleOpen();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onToggleOpen]);

  if (!open) {
    return (
      <aside className="bp-dock-rail" aria-label="右侧栏已收起" data-dock-state="collapsed">
        <button
          type="button"
          className="bp-dock-rail__toggle"
          title="展开右侧栏 (Ctrl+\)"
          aria-label="展开右侧栏"
          onClick={onToggleOpen}
        >
          «
          {attentionCount > 0 && (
            <span className="bp-dock-rail__dot" aria-label={`有 ${attentionCount} 项待处理`}>
              {attentionCount}
            </span>
          )}
        </button>
        <span className="bp-dock-rail__label" title={railTitle}>
          {railTitle}
        </span>
      </aside>
    );
  }

  return (
    <div className="bp-dock-wrap" data-dock-state="open">
      <div className="bp-dock-backdrop" onClick={onToggleOpen} aria-hidden="true" />
      <aside className="bp-dock" aria-label="工作台右侧停靠栏">
        <header className="bp-dock__head">
          <div className="bp-dock__tabs" role="tablist" aria-label="右侧栏视图">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.id}
                disabled={tab.disabled}
                className={activeTab === tab.id ? "bp-dock__tab is-active" : "bp-dock__tab"}
                onClick={() => onTabChange(tab.id)}
              >
                <span>{tab.label}</span>
                {tab.badge !== undefined && tab.badge !== "" && (
                  <span className="bp-dock__badge">{tab.badge}</span>
                )}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="bp-dock__collapse"
            title="收起右侧栏 (Ctrl+\)"
            aria-label="收起右侧栏"
            onClick={onToggleOpen}
          >
            收起 ⇥
          </button>
        </header>
        <div className="bp-dock__body">{children}</div>
      </aside>
    </div>
  );
}
