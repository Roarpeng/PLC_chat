/** 顶栏（阶段节点 + 梯级进度带）+ 底栏确认硬门禁（三级门禁色：读灰 / 写青 / 破坏赭红）。 */
import React, { useRef, useState } from "react";
import {
  assertNoSideEffects,
  canConfirm,
  downloadPackageUrl,
  gateReason,
  shortHash,
  type GFStage,
  type GFState,
} from "../state/greenfield";

export interface GreenfieldGateBarProps {
  state: GFState;
  onShowSummary: () => Promise<Record<string, unknown>>;
  onConfirm: () => void;
  onBeginEdit: () => void;
  onExportMermaid: () => void;
  onExportDraft: () => void;
  onImportDraft: (payload: unknown) => void;
  onGenerateProject?: () => void;
  onDeliverTia?: (mode: "auto" | "package") => void;
  onLoadReference?: () => void;
  onBack: () => void;
}

/** 阶段 → 梯级点亮数（0..8）：蓝图纸上一格一格亮上去。 */
const STAGE_LABELS: Record<GFStage, string> = {
  DRAFT: "草稿",
  LINKABLE: "工艺草案",
  VALIDATING: "待审查",
  FROZEN: "已确认",
  LOCKED: "已锁定",
};

export const GreenfieldGateBar: React.FC<GreenfieldGateBarProps> = ({
  state,
  onShowSummary,
  onConfirm,
  onBeginEdit,
  onExportMermaid,
  onExportDraft,
  onImportDraft,
  onGenerateProject,
  onDeliverTia,
  onLoadReference,
  onBack,
}) => {
  const [summary, setSummary] = useState<Record<string, unknown> | null>(null);
  const [summaryError, setSummaryError] = useState("");
  const importFile = useRef<HTMLInputElement>(null);
  const frozen = state.stage === "FROZEN";
  const latest = state.specs[state.specs.length - 1];
  const ready = canConfirm(state);
  const delivery = state.delivery_summary;
  const pendingBindings = !!state.ir?.tool_cell;

  const openSummary = async () => {
    setSummaryError("");
    try {
      assertNoSideEffects(state);
      setSummary(await onShowSummary());
    } catch (error) {
      setSummaryError(String(error));
    }
  };

  const importFromFile = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    void file.text().then((text) => {
      try {
        onImportDraft(JSON.parse(text) as unknown);
      } catch {
        setSummaryError("草稿文件不是合法 JSON");
      }
    });
    event.target.value = "";
  };

  return (
    <div className="gf-projectbar">
      <header className="gf-topbar" data-ui="greenfield-gate-top">
        <button type="button" className="gf-btn gf-btn--ghost" onClick={onBack}>
          ← 工作台
        </button>
        <div className="gf-topbar__title">工程工作台</div>

        {/* 阶段节点（母题：带桩步块） */}
        <span className={frozen ? "gf-stage-node gf-stage-node--frozen" : "gf-stage-node"}>
          {STAGE_LABELS[state.stage]}
        </span>
        {latest && <span className="gf-muted">{`v${latest.spec_version} · ${shortHash(latest.spec_hash)}`}</span>}

      </header>

      <footer className="gf-gatebar" data-ui="greenfield-gate-bottom">
        <details className="gf-project-files">
          <summary>工程文件 <span aria-hidden="true">⌄</span></summary>
        <div className="gf-gatebar__actions">
          {onLoadReference && <button className="gf-btn gf-btn--ghost" onClick={onLoadReference}>载入参考实例</button>}
          <button type="button" className="gf-btn gf-btn--ghost" onClick={onExportMermaid}>
            导出结构图
          </button>
          <button type="button" className="gf-btn gf-btn--ghost" onClick={onExportDraft}>
            导出草稿
          </button>
          <button type="button" className="gf-btn gf-btn--ghost" onClick={() => importFile.current?.click()}>导入草稿</button>
          <input ref={importFile} type="file" accept="application/json,.json" aria-label="导入草稿文件" hidden onChange={importFromFile} />
          {frozen && (
            <button type="button" className="gf-btn" onClick={onBeginEdit}>
              继续调整 (v+1)
            </button>
          )}
          {delivery && (
            <div className="gf-delivery-badges">
              <span className="gf-chip">AF V1.2 · {delivery.block_count} 块</span>
              <span className="gf-chip">
                Linter {delivery.verification?.linter_error_count ?? 0} 错
              </span>
              <span className="gf-chip">
                %Q 单写 {delivery.verification?.single_writer_audit?.mapped_q_tags ?? 0}/
                {delivery.verification?.single_writer_audit?.total_q_tags ?? 0}
              </span>
            </div>
          )}
        </div>
        </details>

        <div className="gf-gatebar__gate">
          {/* 破坏级（赭红）：改工程状态的两个门 */}
          {frozen && <button
            type="button"
            className="gf-btn"
            disabled={!onGenerateProject}
            title="按 AF V1.2 架构生成标准博途 SCL 工程包"
            onClick={() => onGenerateProject?.()}
          >
            {delivery ? "重新生成标准工程" : "生成标准 AF 博途工程"}
          </button>}
          {frozen && onDeliverTia && (
            <button
              type="button"
              className="gf-btn gf-btn--danger"
              title="真机交付：XML 补充包 + 四层静态门禁 + PCEC 账本，经本机 TIA Openness 自动建项目、导入并编译（首次耗时分钟级；TIA 不可用时诚实降级为人工导入指引）"
              onClick={() => onDeliverTia("auto")}
            >
              写入博途（真机）
            </button>
          )}
          <button
            type="button"
            className="gf-btn gf-btn--primary"
            disabled={frozen || !ready || pendingBindings}
            title={pendingBindings ? "请先完成现场接口绑定；当前可审查与回放工艺草案" : gateReason(state)}
            onClick={() => void openSummary()}
          >
            {pendingBindings ? "待现场绑定" : "确认工艺"}
          </button>
          {frozen && delivery && (
            <a
              className="gf-btn gf-btn--primary"
              href={downloadPackageUrl(state.session_id)}
              download={delivery.zip_filename}
            >
              下载工程包
            </a>
          )}
        </div>

        {summaryError && <div className="gf-bad">{summaryError}</div>}

        {summary && (
          <div className="gf-modal" role="dialog" aria-modal="true" aria-label="确认图中架构与功能"
            onKeyDown={event => { if (event.key === "Escape") setSummary(null); }}>
            <div className="gf-modal__card">
              <div className="gf-modal__title">请确认图中架构与功能</div>
              <div className="gf-muted">
                下面是工程视角摘要。确认后仅冻结规格，不会生成工程、不会写回博途。
              </div>
              <dl className="gf-summary-counts">
                {[["units", "工位"], ["ems", "工序"], ["cms", "设备"],
                  ["control_nodes", "控制节点"], ["steps", "步序"], ["edges", "关联"]].map(([key, label]) =>
                  <div key={key}><dt>{label}</dt><dd>{String(summary[key] ?? 0)}</dd></div>)}
              </dl>
              <p className="gf-summary-profile">{String(summary.af_profile || "AF 标准工程")}</p>
              <details className="gf-summary-details"><summary>查看完整工程字段</summary>
                <pre className="gf-modal__json">{JSON.stringify(summary, null, 2)}</pre>
              </details>
              <div className="gf-modal__actions">
                <button type="button" className="gf-btn gf-btn--ghost" onClick={() => setSummary(null)}>
                  返回修改
                </button>
                <button
                  type="button"
                  className="gf-btn gf-btn--danger"
                  onClick={() => {
                    setSummary(null);
                    onConfirm();
                  }}
                >
                  我已确认，冻结规格
                </button>
              </div>
            </div>
          </div>
        )}
      </footer>
    </div>
  );
};
