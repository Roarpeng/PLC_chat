import { useEffect, useState } from "react";
import { BlueprintMethods } from "./BlueprintMethods";
import { DeviceAnalysis } from "./DeviceAnalysis";
import { DeviceCapabilities } from "./DeviceCapabilities";
import { ResourceReview, type AnalysisAnchor } from "./ResourceReview";
import { BlueprintTargetProbe } from "./BlueprintTargetProbe";
import { BlueprintEvidence } from "./BlueprintEvidence";
import { BlueprintDeliveryPanel, type ExtendedNativeJob } from "./BlueprintDeliveryPanel";
import { CodesysExportPanel } from "./CodesysExportPanel";
import { HardwareProfilePanel, type HardwareFitReport } from "./HardwareProfilePanel";
import {
  BlueprintReplayPanel,
  type ReplayComparePayload,
  type ReplayProviderRef,
} from "./BlueprintReplayPanel";
import type {
  BlueprintConversation,
  BlueprintProposal,
  BlueprintRecord,
  IoBindingView,
  Version,
} from "../state/stationWorkspace";

export type DeliverySubTab =
  | "native"
  | "codesys"
  | "hardware"
  | "replay"
  | "methods"
  | "probe"
  | "records"
  | "capabilities"
  | "resources";

export interface BlueprintStepDeliveryProps {
  project: BlueprintRecord;
  proposal: BlueprintProposal | null;
  conversation: BlueprintConversation | null;
  versions: Version[];
  jobs: ExtendedNativeJob[];
  bindingView: IoBindingView | null;
  replays: ReplayComparePayload | null;
  scanIndex: number;
  busy: boolean;
  activeSubTab?: DeliverySubTab;
  onSubTabChange?: (tab: DeliverySubTab) => void;
  onScanIndexChange: (index: number) => void;
  onReplaysChange: (replays: ReplayComparePayload | null) => void;
  onBuild: (targetSpecHash: string, confirmation: string) => Promise<void>;
  onDownload: (job: ExtendedNativeJob) => Promise<void>;
  onLocateStep: (station: string, step: number) => void;
  onLocateProvider: (provider: ReplayProviderRef) => void;
  onGoStep: (step: "intake" | "blueprint" | "binding" | "runtime") => void;
  onPin?: (expected: unknown[]) => void;
  onUpgrade?: () => void;
  onCoordinate?:(policy:Record<string,unknown>,source:string)=>void;
  anchor?: AnalysisAnchor;
  onAnchor?: (a: AnalysisAnchor) => void;
  onDrill?: (sid: string, step: number) => void;
  onOpenWaveform?: () => void;
  onError: (message: string) => void;
}

export function BlueprintStepDelivery({
  project,
  proposal,
  conversation,
  versions,
  jobs,
  bindingView,
  replays,
  scanIndex,
  busy,
  activeSubTab,
  onSubTabChange,
  onScanIndexChange,
  onReplaysChange,
  onBuild,
  onDownload,
  onLocateStep,
  onLocateProvider,
  onGoStep,
  onError,
  onPin,
  onUpgrade,onCoordinate,
  anchor,
  onAnchor,
  onDrill,
  onOpenWaveform,
}: BlueprintStepDeliveryProps) {
  const [internalSubTab, setInternalSubTab] = useState<DeliverySubTab>(
    anchor ? "resources" : "native",
  );
  const subTab = activeSubTab ?? internalSubTab;
  const setSubTab = (tab: DeliverySubTab) => {
    setInternalSubTab(tab);
    onSubTabChange?.(tab);
  };
  const [showScl, setShowScl] = useState(false);
  const [initialStation, selectStation] = useState("");
  const [fitReport, setFitReport] = useState<HardwareFitReport | null>(null);
  const [waveformOpen, setWaveformOpen] = useState(false);
  const [waveformStationId, setWaveformStationId] = useState("");
  const [waveformStep, setWaveformStep] = useState<number | undefined>(undefined);

  useEffect(() => {
    setFitReport(null);
    setWaveformOpen(false);
  }, [project.project_id, project.spec_hash]);

  if (!project.spec_hash) {
    return (
      <section className="bp-stage-card bp-card" aria-label="步骤 4：验证与生成博途">
        <h2>还没有可验证的蓝图</h2>
        <p>在「需求与资料」中核对工艺、生成蓝图后，即可查看检查结果和回放步骤。</p>
        <div>
          <button type="button" className="bp-primary" onClick={() => onGoStep("intake")}>
            返回需求与资料
          </button>
        </div>
      </section>
    );
  }

  const afMeta = (project.af_manifest || {}) as {
    ob_rule?: string;
    violations?: { rule?: string; message?: string }[];
    tag_table?: string;
    units?: unknown[];
  };
  const checked = Array.isArray(afMeta.violations);
  const violations = afMeta.violations || [];
  const obRule = afMeta.ob_rule || "[uu][ee][t]";
  const sclEntries = Object.entries(project.scl || {});
  const summary = bindingView?.summary;
  const ioReadyText = summary
    ? summary.total
      ? `${summary.bound}/${summary.total} 已绑定`
      : "暂无外部 IO 信号"
    : `${project.project?.signal_count ?? 0} 个逻辑信号`;

  return (
    <section className="bp-stage-card" aria-label="步骤 4：验证与生成博途">
      {/* Top AF V3.0 Compliance Card */}
      <div className="bp-card" style={{ marginBottom: "16px" }}>
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">STEP 4 · AUTOMATION FRAMEWORK V3.0 合规体检与工程生成</span>
            <h2>AF V3.0 ({obRule}) · 静态与结构检查</h2>
          </div>
          <div className="bp-card__actions">
            <button type="button" disabled={!sclEntries.length} onClick={() => setShowScl((v) => !v)}>
              {showScl ? "收起生成源码" : `预览生成源码 (${sclEntries.length})`}
            </button>
            <button type="button" onClick={() => onGoStep("binding")}>
              返回调整 IO 绑定
            </button>
            <button type="button" className="bp-primary" onClick={() => onGoStep("runtime")}>
              下一步：调试运行 →
            </button>
          </div>
        </div>

        <div className="bp-kpi-strip">
          <div className="bp-kpi">
            <span>AF 结构检查</span>
            <strong
              className={!checked ? "bp-text-warn" : violations.length === 0 ? "bp-text-ok" : "bp-text-err"}
            >
              {!checked
                ? "暂无检查结果"
                : violations.length === 0
                  ? "0 违规 · 通过"
                  : `${violations.length} 项待修复`}
            </strong>
          </div>
          <div className="bp-kpi">
            <span>执行工站数</span>
            <strong>{project.project?.stations?.length ?? 0}</strong>
          </div>
          <div className="bp-kpi">
            <span>当前蓝图 IO 绑定</span>
            <strong className={summary && summary.pending > 0 ? "bp-text-warn" : "bp-text-ok"}>
              {ioReadyText}
            </strong>
          </div>
          <div className="bp-kpi">
            <span>导出产线产物</span>
            <strong>
              {sclEntries.length} 个 SCL{afMeta.tag_table ? " + PLC_IO.xml" : ""}
            </strong>
          </div>
          <div className="bp-kpi">
            <span>硬件 Fit Gate</span>
            <strong
              className={
                !fitReport ? "bp-text-warn" : fitReport.passed ? "bp-text-ok" : "bp-text-err"
              }
            >
              {!fitReport
                ? "待执行 Fit Check"
                : fitReport.passed
                  ? `通过 (${fitReport.target_family.toUpperCase()})`
                  : `${fitReport.findings.filter((f) => f.severity === "error").length || 1} 项阻塞`}
            </strong>
          </div>
        </div>

        {showScl && sclEntries.length > 0 && (
          <div className="bp-source" style={{ marginTop: "12px" }}>
            {sclEntries.map(([path, text]) => (
              <details key={path}>
                <summary className="bp-mono">{path}</summary>
                <pre>{String(text)}</pre>
              </details>
            ))}
          </div>
        )}
      </div>

      <div className="bp-card">
        <div className="bp-subtabs">
          <button type="button" aria-current={subTab === "native"} onClick={() => setSubTab("native")}>
            生成博途 V19 工程 (.zap19)
          </button>
          <button type="button" aria-current={subTab === "codesys"} onClick={() => setSubTab("codesys")}>
            导出 CODESYS V3.5 (L1)
          </button>
          <button type="button" aria-current={subTab === "hardware"} onClick={() => setSubTab("hardware")}>
            硬件与平台绑定
          </button>
          <button type="button" aria-current={subTab === "replay"} onClick={() => setSubTab("replay")}>
            循环扫描仿真回放
          </button>
          <button
            type="button"
            aria-current={subTab === "capabilities"}
            onClick={() => setSubTab("capabilities")}
          >
            设备能力
          </button>
          <button type="button" aria-current={subTab === "resources"} onClick={() => setSubTab("resources")}>
            资源与恢复
          </button>
          <button type="button" aria-current={subTab === "methods"} onClick={() => setSubTab("methods")}>
            工程方法核对
          </button>
          <button type="button" aria-current={subTab === "probe"} onClick={() => setSubTab("probe")}>
            跨平台验证
          </button>
          <button type="button" aria-current={subTab === "records"} onClick={() => setSubTab("records")}>
            需求与交接
          </button>
        </div>

        {subTab === "resources" ? (
          proposal ? (
            <p>当前有蓝图草案，请先应用或关闭，再选择已保存版本的回放。</p>
          ) : (
            <ResourceReview
              key={project.project_id + project.spec_hash}
              project={project}
              locate={onDrill || onLocateStep}
              anchor={anchor}
              onAnchor={onAnchor}
              initialStation={initialStation}
              onCoordinate={onCoordinate}
              setReplay={onReplaysChange}
              setIndex={onScanIndexChange}
            />
          )
        ) : subTab === "capabilities" ? (
          <DeviceCapabilities
            key={project.project_id + project.spec_hash}
            project={project}
            locate={onLocateStep}
            upgrade={busy || proposal ? undefined : onUpgrade}
            onResource={
              busy || proposal
                ? undefined
                : (sid) => {
                    selectStation(sid);
                    setSubTab("resources");
                  }
            }
          />
        ) : subTab === "records" ? (
          <BlueprintEvidence
            key={project.project_id + project.spec_hash}
            project={project}
            locate={onLocateStep}
            pin={busy || proposal ? undefined : onPin}
          />
        ) : subTab === "probe" ? (
          <BlueprintTargetProbe key={project.project_id + project.spec_hash} project={project} />
        ) : subTab === "methods" ? (
          <BlueprintMethods
            key={project.project_id + project.spec_hash}
            project={project}
            onLocate={onLocateStep}
            onPin={busy || proposal ? undefined : onPin}
          />
        ) : subTab === "hardware" ? (
          <HardwareProfilePanel
            key={`${project.project_id}:${project.spec_hash}`}
            projectId={project.project_id}
            specHash={project.spec_hash}
            onError={onError}
            onFitChange={setFitReport}
          />
        ) : subTab === "codesys" ? (
          <CodesysExportPanel
            key={`${project.project_id}:${project.spec_hash}`}
            projectId={project.project_id}
            specHash={project.spec_hash}
            onError={onError}
          />
        ) : subTab === "native" ? (
          <BlueprintDeliveryPanel
            bindingView={bindingView}
            project={project}
            proposal={proposal}
            versions={versions}
            jobs={jobs}
            busy={busy}
            onBuild={onBuild}
            onDownload={onDownload}
          />
        ) : waveformOpen && project.project?.stations?.length ? (
          (() => {
            const stations = project.project.stations;
            const targetStation =
              stations.find((s) => s.station === waveformStationId) || stations[0];
            return (
              <div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center", marginBottom: "10px" }}>
                  <button type="button" onClick={() => setWaveformOpen(false)}>
                    ← 返回循环扫描仿真回放
                  </button>
                  <label>
                    单站波形工站{" "}
                    <select
                      aria-label="单站波形工站"
                      value={targetStation.station}
                      onChange={(e) => {
                        setWaveformStationId(e.target.value);
                        setWaveformStep(undefined);
                      }}
                    >
                      {stations.map((st) => (
                        <option key={st.station} value={st.station}>
                          {st.name} · {st.station}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <DeviceAnalysis
                  project={project.project}
                  pid={project.project_id}
                  hash={proposal ? proposal.candidate_hash : project.spec_hash}
                  station={targetStation}
                  view={{ analysisMode: "timing", selected_step: waveformStep }}
                  candidate={!!proposal}
                  replay={replays}
                  index={scanIndex}
                  liveFrames={[]}
                  live={false}
                  selectReplay={(value, i) => {
                    onReplaysChange(value);
                    onScanIndexChange(i);
                  }}
                  onIndex={onScanIndexChange}
                  onView={(patch) => {
                    if ("selected_step" in patch) setWaveformStep(patch.selected_step);
                  }}
                  onJump={(sid, step) => {
                    setWaveformStationId(sid);
                    setWaveformStep(step);
                    onLocateStep(sid, step);
                  }}
                  onBack={() => setWaveformOpen(false)}
                />
              </div>
            );
          })()
        ) : (
          <BlueprintReplayPanel
            project={project}
            conversation={conversation}
            proposal={proposal}
            busy={busy}
            replays={replays}
            scanIndex={scanIndex}
            canReturnOrigin={false}
            onScanIndexChange={onScanIndexChange}
            onReplaysChange={onReplaysChange}
            onLocateStep={onLocateStep}
            onLocateProvider={onLocateProvider}
            onReturnOrigin={() => {}}
            onError={onError}
            onOpenWaveform={() => {
              if (onOpenWaveform) {
                onOpenWaveform();
                return;
              }
              if (project.project?.stations?.length) {
                setWaveformStationId((prev) => prev || project.project.stations[0].station);
                setWaveformOpen(true);
              } else if (onDrill) {
                onDrill("", 0);
              }
            }}
          />
        )}
      </div>
    </section>
  );
}
