import { useEffect, useState } from "react";
import type { BlueprintStation, BlueprintView } from "../state/stationWorkspace";
import type { BindingSubTab } from "./BlueprintStepBinding";
import type { DeliverySubTab } from "./BlueprintStepDelivery";
import type { DockStepId } from "./WorkspaceRightDock";

/** 根据视口宽度与本地偏好计算左侧工程树默认展开状态。 */
export function resolveDefaultNavOpen(viewportWidth: number, savedPref: boolean | null): boolean {
  if (viewportWidth < 1440) return false;
  return savedPref ?? true;
}

type NavGroupId = "intake" | "blueprint" | "binding" | "delivery" | "runtime";

const DELIVERY_ITEMS: { id: DeliverySubTab; label: string }[] = [
  { id: "native", label: "生成博途 V19" },
  { id: "codesys", label: "导出 CODESYS (L1)" },
  { id: "hardware", label: "硬件与平台绑定" },
  { id: "replay", label: "循环扫描仿真回放" },
  { id: "capabilities", label: "设备能力" },
  { id: "resources", label: "资源与恢复" },
  { id: "methods", label: "工程方法核对" },
  { id: "probe", label: "跨平台验证" },
  { id: "records", label: "需求与交接" },
];

const BINDING_ITEMS: { id: BindingSubTab; label: string }[] = [
  { id: "io", label: "实体 IO 点位表" },
  { id: "host", label: "上位机 DB_Host" },
  { id: "db", label: "已解析博途 DB" },
];

export interface WorkspaceNavTreeProps {
  open: boolean;
  onToggleOpen: () => void;
  onCloseMobile?: () => void;
  activeStep: DockStepId;
  view: BlueprintView;
  stations: BlueprintStation[];
  stationText: (id: string) => string;
  hasBlueprint: boolean;
  documentsCount: number;
  intakePct: number;
  ioSummary?: { total: number; bound: number; pending: number; conflicts: number } | null;
  afChecked: boolean;
  afViolationsCount: number;
  jobsCount: number;
  runtimeConnected: boolean;
  bindingSubTab: BindingSubTab;
  deliverySubTab: DeliverySubTab;
  onSelectOverview: () => void;
  onSelectIntake: (focus?: "craft" | "docs") => void;
  onSelectBlueprintOverview: () => void;
  onSelectBlueprintStation: (stationId: string) => void;
  onSelectBinding: (subTab: BindingSubTab) => void;
  onSelectDelivery: (subTab: DeliverySubTab) => void;
  onSelectRuntimeOverview: () => void;
  onSelectRuntimeStation: (stationId: string) => void;
}

export function WorkspaceNavTree({
  open,
  onToggleOpen,
  onCloseMobile,
  activeStep,
  view,
  stations,
  stationText,
  hasBlueprint,
  documentsCount,
  intakePct,
  ioSummary,
  afChecked,
  afViolationsCount,
  jobsCount,
  runtimeConnected,
  bindingSubTab,
  deliverySubTab,
  onSelectOverview,
  onSelectIntake,
  onSelectBlueprintOverview,
  onSelectBlueprintStation,
  onSelectBinding,
  onSelectDelivery,
  onSelectRuntimeOverview,
  onSelectRuntimeStation,
}: WorkspaceNavTreeProps) {
  const [expanded, setExpanded] = useState<Record<NavGroupId, boolean>>({
    intake: activeStep === "intake",
    blueprint: activeStep === "blueprint" || activeStep === "overview",
    binding: activeStep === "binding",
    delivery: activeStep === "delivery",
    runtime: activeStep === "runtime",
  });

  useEffect(() => {
    if (activeStep !== "overview") {
      setExpanded((prev) => (prev[activeStep] ? prev : { ...prev, [activeStep]: true }));
    }
  }, [activeStep]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        onToggleOpen();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onToggleOpen]);

  const toggleGroup = (id: NavGroupId) => {
    setExpanded((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const afterLeafSelect = () => {
    if (typeof window !== "undefined" && window.innerWidth < 1280) {
      onCloseMobile?.();
    }
  };

  const intakeTone = hasBlueprint || intakePct >= 100 ? "ok" : documentsCount > 0 || intakePct > 0 ? "warn" : "muted";
  const blueprintTone = hasBlueprint ? "ok" : "muted";
  const bindingTone = !ioSummary || ioSummary.total === 0
    ? "muted"
    : ioSummary.conflicts > 0
      ? "err"
      : ioSummary.pending > 0
        ? "warn"
        : "ok";
  const deliveryTone = !hasBlueprint
    ? "muted"
    : !afChecked
      ? "warn"
      : afViolationsCount > 0
        ? "err"
        : "ok";
  const runtimeTone = runtimeConnected ? "ok" : "muted";

  if (!open) {
    const railItems: {
      id: DockStepId;
      icon: string;
      label: string;
      tone?: "ok" | "warn" | "err" | "muted";
      onClick: () => void;
    }[] = [
      { id: "overview", icon: "总", label: "工程总览", onClick: onSelectOverview },
      { id: "intake", icon: "①", label: "① 需求与资料", tone: intakeTone, onClick: () => onSelectIntake("craft") },
      { id: "blueprint", icon: "②", label: "② 逻辑蓝图", tone: blueprintTone, onClick: onSelectBlueprintOverview },
      { id: "binding", icon: "③", label: "③ 实体 IO 与通信", tone: bindingTone, onClick: () => onSelectBinding(bindingSubTab) },
      { id: "delivery", icon: "④", label: "④ 验证与生成博途", tone: deliveryTone, onClick: () => onSelectDelivery(deliverySubTab) },
      { id: "runtime", icon: "⑤", label: "⑤ 调试运行", tone: runtimeTone, onClick: onSelectRuntimeOverview },
    ];

    return (
      <aside className="bp-nav-rail" aria-label="工程目录已收起" data-nav-state="collapsed">
        <button
          type="button"
          className="bp-nav-rail__toggle"
          title="展开工程目录 (Ctrl+B)"
          aria-label="展开工程目录"
          onClick={onToggleOpen}
        >
          ⇥
        </button>
        {railItems.map((item) => (
          <button
            key={item.id}
            type="button"
            className={activeStep === item.id ? "bp-nav-rail__item is-active" : "bp-nav-rail__item"}
            title={item.label}
            aria-label={item.label}
            aria-current={activeStep === item.id ? "page" : undefined}
            onClick={item.onClick}
          >
            <span>{item.icon}</span>
            {item.tone && <span className={`bp-nav-dot is-${item.tone}`} aria-hidden="true" />}
          </button>
        ))}
      </aside>
    );
  }

  return (
    <div className="bp-nav-wrap" data-nav-state="open">
      <div className="bp-nav-backdrop" onClick={onToggleOpen} aria-hidden="true" />
      <aside className="bp-nav-tree" aria-label="工程项目树">
        <header className="bp-nav-tree__head">
          <strong>工程目录</strong>
          <button
            type="button"
            className="bp-nav-tree__collapse"
            title="收起工程目录 (Ctrl+B)"
            aria-label="收起工程目录"
            onClick={onToggleOpen}
          >
            ⇤
          </button>
        </header>

        <nav className="bp-nav-tree__body">
          <button
            type="button"
            className={activeStep === "overview" ? "bp-nav-root is-active" : "bp-nav-root"}
            aria-current={activeStep === "overview" ? "page" : undefined}
            onClick={() => {
              onSelectOverview();
              afterLeafSelect();
            }}
          >
            <span>工程总览（5 步卡片）</span>
          </button>

          {/* 1. 需求与资料 */}
          <div className="bp-nav-group">
            <div className={activeStep === "intake" ? "bp-nav-item is-active" : "bp-nav-item"}>
              <button
                type="button"
                className="bp-nav-item__caret"
                aria-expanded={expanded.intake}
                aria-label="展开或收起需求与资料"
                onClick={() => toggleGroup("intake")}
              >
                {expanded.intake ? "▾" : "▸"}
              </button>
              <button
                type="button"
                className="bp-nav-item__main"
                onClick={() => {
                  onSelectIntake("craft");
                  afterLeafSelect();
                }}
              >
                <span className={`bp-nav-dot is-${intakeTone}`} aria-hidden="true" />
                <span className="bp-nav-item__label">① 需求与资料</span>
                <span className="bp-nav-item__badge">
                  {documentsCount ? `${documentsCount} 资料` : `${intakePct}%`}
                </span>
              </button>
            </div>
            {expanded.intake && (
              <div className="bp-nav-children">
                <button
                  type="button"
                  className={activeStep === "intake" ? "bp-nav-child is-active" : "bp-nav-child"}
                  onClick={() => {
                    onSelectIntake("craft");
                    afterLeafSelect();
                  }}
                >
                  工艺结构与生成
                </button>
                <button
                  type="button"
                  className="bp-nav-child"
                  onClick={() => {
                    onSelectIntake("docs");
                    afterLeafSelect();
                  }}
                >
                  点表与通信资料
                </button>
              </div>
            )}
          </div>

          {/* 2. 逻辑蓝图 */}
          <div className="bp-nav-group">
            <div className={activeStep === "blueprint" ? "bp-nav-item is-active" : "bp-nav-item"}>
              <button
                type="button"
                className="bp-nav-item__caret"
                aria-expanded={expanded.blueprint}
                aria-label="展开或收起逻辑蓝图"
                onClick={() => toggleGroup("blueprint")}
              >
                {expanded.blueprint ? "▾" : "▸"}
              </button>
              <button
                type="button"
                className="bp-nav-item__main"
                onClick={() => {
                  onSelectBlueprintOverview();
                  afterLeafSelect();
                }}
              >
                <span className={`bp-nav-dot is-${blueprintTone}`} aria-hidden="true" />
                <span className="bp-nav-item__label">② 逻辑蓝图</span>
                {stations.length > 0 && (
                  <span className="bp-nav-item__badge">{stations.length} 工站</span>
                )}
              </button>
            </div>
            {expanded.blueprint && (
              <div className="bp-nav-children">
                <button
                  type="button"
                  className={
                    activeStep === "blueprint" && view.level === "project"
                      ? "bp-nav-child is-active"
                      : "bp-nav-child"
                  }
                  onClick={() => {
                    onSelectBlueprintOverview();
                    afterLeafSelect();
                  }}
                >
                  项目总图
                </button>
                {stations.map((st) => (
                  <button
                    key={st.station}
                    type="button"
                    className={
                      activeStep === "blueprint" &&
                      view.level === "station" &&
                      view.station === st.station
                        ? "bp-nav-child is-active"
                        : "bp-nav-child"
                    }
                    title={`${stationText(st.station)} (${st.station})`}
                    onClick={() => {
                      onSelectBlueprintStation(st.station);
                      afterLeafSelect();
                    }}
                  >
                    <span className="bp-nav-child__code">{st.station}</span>
                    <span className="bp-nav-child__name">{stationText(st.station)}</span>
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* 3. 实体 IO 与通信 */}
          <div className="bp-nav-group">
            <div className={activeStep === "binding" ? "bp-nav-item is-active" : "bp-nav-item"}>
              <button
                type="button"
                className="bp-nav-item__caret"
                aria-expanded={expanded.binding}
                aria-label="展开或收起实体 IO 与通信"
                onClick={() => toggleGroup("binding")}
              >
                {expanded.binding ? "▾" : "▸"}
              </button>
              <button
                type="button"
                className="bp-nav-item__main"
                onClick={() => {
                  onSelectBinding(bindingSubTab);
                  afterLeafSelect();
                }}
              >
                <span className={`bp-nav-dot is-${bindingTone}`} aria-hidden="true" />
                <span className="bp-nav-item__label">③ 实体 IO 与通信</span>
                {ioSummary && ioSummary.total > 0 && (
                  <span className="bp-nav-item__badge">
                    {ioSummary.bound}/{ioSummary.total}
                  </span>
                )}
              </button>
            </div>
            {expanded.binding && (
              <div className="bp-nav-children">
                {BINDING_ITEMS.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={
                      activeStep === "binding" && bindingSubTab === item.id
                        ? "bp-nav-child is-active"
                        : "bp-nav-child"
                    }
                    onClick={() => {
                      onSelectBinding(item.id);
                      afterLeafSelect();
                    }}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* 4. 验证与生成博途 */}
          <div className="bp-nav-group">
            <div className={activeStep === "delivery" ? "bp-nav-item is-active" : "bp-nav-item"}>
              <button
                type="button"
                className="bp-nav-item__caret"
                aria-expanded={expanded.delivery}
                aria-label="展开或收起验证与生成博途"
                onClick={() => toggleGroup("delivery")}
              >
                {expanded.delivery ? "▾" : "▸"}
              </button>
              <button
                type="button"
                className="bp-nav-item__main"
                onClick={() => {
                  onSelectDelivery(deliverySubTab);
                  afterLeafSelect();
                }}
              >
                <span className={`bp-nav-dot is-${deliveryTone}`} aria-hidden="true" />
                <span className="bp-nav-item__label">④ 验证与生成博途</span>
                <span className="bp-nav-item__badge">
                  {jobsCount
                    ? `${jobsCount} 构建`
                    : afChecked
                      ? afViolationsCount === 0
                        ? "通过"
                        : `${afViolationsCount} 违规`
                      : "未检"}
                </span>
              </button>
            </div>
            {expanded.delivery && (
              <div className="bp-nav-children">
                {DELIVERY_ITEMS.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={
                      activeStep === "delivery" && deliverySubTab === item.id
                        ? "bp-nav-child is-active"
                        : "bp-nav-child"
                    }
                    onClick={() => {
                      onSelectDelivery(item.id);
                      afterLeafSelect();
                    }}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* 5. 调试运行 */}
          <div className="bp-nav-group">
            <div className={activeStep === "runtime" ? "bp-nav-item is-active" : "bp-nav-item"}>
              <button
                type="button"
                className="bp-nav-item__caret"
                aria-expanded={expanded.runtime}
                aria-label="展开或收起调试运行"
                onClick={() => toggleGroup("runtime")}
              >
                {expanded.runtime ? "▾" : "▸"}
              </button>
              <button
                type="button"
                className="bp-nav-item__main"
                onClick={() => {
                  onSelectRuntimeOverview();
                  afterLeafSelect();
                }}
              >
                <span className={`bp-nav-dot is-${runtimeTone}`} aria-hidden="true" />
                <span className="bp-nav-item__label">⑤ 调试运行</span>
                <span className="bp-nav-item__badge">
                  {runtimeConnected ? "在线" : "未连"}
                </span>
              </button>
            </div>
            {expanded.runtime && (
              <div className="bp-nav-children">
                <button
                  type="button"
                  className={
                    activeStep === "runtime" && view.level === "project"
                      ? "bp-nav-child is-active"
                      : "bp-nav-child"
                  }
                  onClick={() => {
                    onSelectRuntimeOverview();
                    afterLeafSelect();
                  }}
                >
                  在线总图
                </button>
                {stations.map((st) => (
                  <button
                    key={st.station}
                    type="button"
                    className={
                      activeStep === "runtime" &&
                      view.level === "station" &&
                      view.station === st.station
                        ? "bp-nav-child is-active"
                        : "bp-nav-child"
                    }
                    onClick={() => {
                      onSelectRuntimeStation(st.station);
                      afterLeafSelect();
                    }}
                  >
                    <span className="bp-nav-child__code">{st.station}</span>
                    <span className="bp-nav-child__name">{stationText(st.station)}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </nav>
      </aside>
    </div>
  );
}
