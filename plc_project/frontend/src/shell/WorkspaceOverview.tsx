import type { BlueprintStation } from "../state/stationWorkspace";
import type { DeliverySubTab } from "./BlueprintStepDelivery";

export interface WorkspaceOverviewProps {
  projectName: string;
  sourceLabelText: string;
  specHash: string;
  stations: BlueprintStation[];
  stationText: (id: string) => string;
  unconfirmedAssumptionsCount: number;
  documentsCount: number;
  intakePct: number;
  ioSummary?: { total: number; bound: number; pending: number; conflicts: number } | null;
  afChecked: boolean;
  afViolationsCount: number;
  jobsCount: number;
  runtimeConnected: boolean;
  dockOpen: boolean;
  onSelectStep: (step: "intake" | "blueprint" | "binding" | "delivery" | "runtime") => void;
  onSelectStation: (stationId: string) => void;
  onSelectDeliveryTab: (tab: DeliverySubTab) => void;
  onOpenChat: () => void;
}

export function WorkspaceOverview({
  projectName,
  sourceLabelText,
  specHash,
  stations,
  stationText,
  unconfirmedAssumptionsCount,
  documentsCount,
  intakePct,
  ioSummary,
  afChecked,
  afViolationsCount,
  jobsCount,
  runtimeConnected,
  dockOpen,
  onSelectStep,
  onSelectStation,
  onSelectDeliveryTab,
  onOpenChat,
}: WorkspaceOverviewProps) {
  const shortHash = specHash ? specHash.slice(0, 12) : "未生成";
  const hasBlueprint = Boolean(specHash);
  const ioLabel = ioSummary
    ? ioSummary.total > 0
      ? `${ioSummary.bound}/${ioSummary.total} 已绑定`
      : "暂无外部 IO"
    : "待识别或加载中";
  const afLabel = !hasBlueprint
    ? "需先生成蓝图"
    : !afChecked
      ? "待执行静态检查"
      : afViolationsCount === 0
        ? "0 违规 · 通过"
        : `${afViolationsCount} 项待修复`;

  return (
    <section className="bp-overview" aria-label="工程总览">
      <div className="bp-card bp-overview__hero">
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">ENGINEERING OVERVIEW · {sourceLabelText}</span>
            <h2>{projectName}</h2>
            <p className="bp-muted">
              点击下方卡片直接进入对应工程阶段，或通过左侧工程树直达工站与子页面。
            </p>
          </div>
          <div className="bp-card__actions">
            <button
              type="button"
              className="bp-primary"
              onClick={() => onSelectStep(hasBlueprint ? "blueprint" : "intake")}
            >
              {hasBlueprint ? "进入 ② 逻辑蓝图 →" : "进入 ① 需求与资料 →"}
            </button>
            {!dockOpen && (
              <button type="button" onClick={onOpenChat}>
                展开对话助手
              </button>
            )}
          </div>
        </div>

        <div className="bp-kpi-strip">
          <div className="bp-kpi">
            <span>当前蓝图版本</span>
            <strong className="bp-mono">{shortHash}</strong>
          </div>
          <div className="bp-kpi">
            <span>可执行工站</span>
            <strong>{stations.length} 个</strong>
          </div>
          <div className="bp-kpi">
            <span>实体 IO 绑定</span>
            <strong
              className={
                ioSummary && ioSummary.conflicts > 0
                  ? "bp-text-err"
                  : ioSummary && ioSummary.pending > 0
                    ? "bp-text-warn"
                    : "bp-text-ok"
              }
            >
              {ioLabel}
            </strong>
          </div>
          <div className="bp-kpi">
            <span>AF V3.0 合规</span>
            <strong
              className={
                !hasBlueprint || !afChecked
                  ? "bp-text-warn"
                  : afViolationsCount === 0
                    ? "bp-text-ok"
                    : "bp-text-err"
              }
            >
              {afLabel}
            </strong>
          </div>
        </div>
      </div>

      <div className="bp-overview-grid">
        {/* Card 1: 需求与资料 */}
        <article
          className="bp-overview-card"
          tabIndex={0}
          onClick={() => onSelectStep("intake")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectStep("intake");
            }
          }}
        >
          <div className="bp-overview-card__head">
            <span className="bp-eyebrow">STEP 01</span>
            <span className="bp-pill bp-pill--accent">梳理 {intakePct}%</span>
          </div>
          <h3>① 需求与资料</h3>
          <p className="bp-muted">
            通过右侧访谈梳理工艺动作与约束，上传 IO 点表、博途 PDF 或 DB_Host 通信表。
          </p>
          <div className="bp-overview-card__meta">
            <span>已解析资料：{documentsCount} 份</span>
          </div>
          <div className="bp-overview-card__foot">
            <span className="bp-overview-card__cta">进入需求与资料 →</span>
          </div>
        </article>

        {/* Card 2: 逻辑蓝图 */}
        <article
          className="bp-overview-card"
          tabIndex={0}
          onClick={() => onSelectStep("blueprint")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectStep("blueprint");
            }
          }}
        >
          <div className="bp-overview-card__head">
            <span className="bp-eyebrow">STEP 02</span>
            <span className={`bp-pill ${hasBlueprint ? "bp-pill--ok" : "bp-pill--muted"}`}>
              {stations.length} 工站
            </span>
          </div>
          <h3>② 逻辑蓝图</h3>
          <p className="bp-muted">
            查看站间协同总图、进入工站编排步序与条件，并在右侧以自然语言或编辑器修改。
          </p>
          <div className="bp-overview-card__meta">
            <span>
              {unconfirmedAssumptionsCount > 0
                ? `待核对工艺假设：${unconfirmedAssumptionsCount} 项`
                : `版本：${shortHash}`}
            </span>
          </div>
          {stations.length > 0 && (
            <div className="bp-chip-row">
              {stations.slice(0, 4).map((st) => (
                <button
                  key={st.station}
                  type="button"
                  className="bp-chip-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectStation(st.station);
                  }}
                >
                  {stationText(st.station)}
                </button>
              ))}
              {stations.length > 4 && (
                <span className="bp-muted">+{stations.length - 4}</span>
              )}
            </div>
          )}
          <div className="bp-overview-card__foot">
            <span className="bp-overview-card__cta">进入逻辑蓝图 →</span>
          </div>
        </article>

        {/* Card 3: 实体 IO 与通信绑定 */}
        <article
          className="bp-overview-card"
          tabIndex={0}
          onClick={() => onSelectStep("binding")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectStep("binding");
            }
          }}
        >
          <div className="bp-overview-card__head">
            <span className="bp-eyebrow">STEP 03</span>
            <span
              className={`bp-pill ${
                ioSummary && ioSummary.conflicts > 0
                  ? "bp-pill--err"
                  : ioSummary && ioSummary.pending > 0
                    ? "bp-pill--warn"
                    : "bp-pill--ok"
              }`}
            >
              {ioSummary && ioSummary.total > 0 ? `${ioSummary.bound}/${ioSummary.total}` : "待绑定"}
            </span>
          </div>
          <h3>③ 实体 IO 与通信绑定</h3>
          <p className="bp-muted">
            将逻辑信号严格溯源匹配至资料中的 %I/%Q 物理地址，并同步维护 DB_Host 上位机字段。
          </p>
          <div className="bp-overview-card__meta">
            <span>
              {ioSummary
                ? `待绑定 ${ioSummary.pending} · 冲突 ${ioSummary.conflicts}`
                : "进入后加载绑定视图"}
            </span>
          </div>
          <div className="bp-overview-card__foot">
            <span className="bp-overview-card__cta">进入 IO 与通信绑定 →</span>
          </div>
        </article>

        {/* Card 4: 验证与生成博途 */}
        <article
          className="bp-overview-card"
          tabIndex={0}
          onClick={() => onSelectStep("delivery")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectStep("delivery");
            }
          }}
        >
          <div className="bp-overview-card__head">
            <span className="bp-eyebrow">STEP 04</span>
            <span
              className={`bp-pill ${
                !hasBlueprint || !afChecked
                  ? "bp-pill--warn"
                  : afViolationsCount === 0
                    ? "bp-pill--ok"
                    : "bp-pill--err"
              }`}
            >
              {jobsCount ? `${jobsCount} 构建` : afLabel}
            </span>
          </div>
          <h3>④ 验证与生成博途</h3>
          <p className="bp-muted">
            核对 AF V3.0 合规项、运行循环扫描仿真回放，并调用 TIA V19 编译生成 .zap19 工程。
          </p>
          <div className="bp-chip-row">
            <button
              type="button"
              className="bp-chip-btn"
              onClick={(e) => {
                e.stopPropagation();
                onSelectDeliveryTab("native");
              }}
            >
              生成 .zap19
            </button>
            <button
              type="button"
              className="bp-chip-btn"
              onClick={(e) => {
                e.stopPropagation();
                onSelectDeliveryTab("replay");
              }}
            >
              仿真回放
            </button>
          </div>
          <div className="bp-overview-card__foot">
            <span className="bp-overview-card__cta">进入验证与交付 →</span>
          </div>
        </article>

        {/* Card 5: 调试运行 */}
        <article
          className="bp-overview-card"
          tabIndex={0}
          onClick={() => onSelectStep("runtime")}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectStep("runtime");
            }
          }}
        >
          <div className="bp-overview-card__head">
            <span className="bp-eyebrow">STEP 05</span>
            <span className={`bp-pill ${runtimeConnected ? "bp-pill--ok" : "bp-pill--muted"}`}>
              {runtimeConnected ? "监控中" : "未连接"}
            </span>
          </div>
          <h3>⑤ 调试运行</h3>
          <p className="bp-muted">
            连接 PLCSIM 或真机 PLC，只读监视步序实时态、等待阻塞链路、报警定位与变量表。
          </p>
          <div className="bp-overview-card__meta">
            <span>{runtimeConnected ? "已连接在线会话" : "支持 PLCSIM / OPC UA 只读监控"}</span>
          </div>
          <div className="bp-overview-card__foot">
            <span className="bp-overview-card__cta">进入调试运行 →</span>
          </div>
        </article>
      </div>
    </section>
  );
}
