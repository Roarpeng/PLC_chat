import { useEffect, useState } from "react";
import {CaptureQuality} from "./CaptureQuality";
import { GatewayError } from "../lib/plcGateway";
import {
  blueprintApi,
  kukaScans,
  type BlueprintConversation,
  type BlueprintProposal,
  type BlueprintRecord,
  type CellReplay,
  type ReplayCompareResponse,
} from "../state/stationWorkspace";

export interface ReplayProviderRef {
  reference: string;
  source: string;
  endpoint: string;
}

export interface ReplayConditionState {
  kind?:string;
  expression: string;
  step: number;
  expected?: boolean | string | number;
  observed: boolean | string | number | null;
  missing?: string[];
  providers?: ReplayProviderRef[];
}

export interface ReplayStationState {
  step: number;
  name: string;
  state: string;
  alarm?: string;
  tool_on?: boolean;
  actions?: { call: string; args: unknown[]; index?: number }[];
  condition?: ReplayConditionState;
  ports?: Record<string, unknown>;
}

export interface ReplayScanEntry {
  scan: number;
  stations: Record<string, ReplayStationState>;
  links?: Record<string, unknown>;
  main?: {
    o_bFault?: boolean;
    o_iStep?: number;
    [key: string]: unknown;
  };
}

export interface ReplayComparePayload extends Omit<ReplayCompareResponse, "before" | "after"> {
  scenario_sha256?: string;
  before: CellReplay & { trace: ReplayScanEntry[] };
  after: CellReplay & { trace: ReplayScanEntry[] };
}

export interface ReplayPreset {
  id: string;
  name: string;
  description: string;
  scans: () => Record<string, unknown>[];
}

export const REPLAY_PRESETS: ReplayPreset[] = [
  {
    id: "kuka-normal",
    name: "KUKA 正常作业",
    description: "无换电请求，机器人按主路径正常完成作业",
    scans: () => kukaScans(false),
  },
  {
    id: "kuka-swap-jitter",
    name: "KUKA 作业中换电(400ms抖动+600ms完成)",
    description: "扫描 20 触发低电请求，扫描 40..43 出现 400ms 抖动脉冲，扫描 60 起连续保持完成信号",
    scans: () => kukaScans(true),
  },
  {
    id: "two-station-double-handoff",
    name: "双站两次握手交接",
    description: "连续发起两次 Start 交接，核对每次握手复位后才允许下一次加工",
    scans: () => [
      { dt_ms: 100, host: { Start: true }, status: {} },
      ...Array.from({ length: 8 }, () => ({ dt_ms: 100, host: { Start: false }, status: {} })),
      { dt_ms: 100, host: { Start: true }, status: {} },
      ...Array.from({ length: 10 }, () => ({ dt_ms: 100, host: { Start: false }, status: {} })),
    ],
  },
  {
    id: "station-missing-permit",
    name: "加工站缺许可阻塞",
    description: "上游已发起或主控启动，但缺少下游/安全许可条件，工站保持等待态",
    scans: () =>
      Array.from({ length: 12 }, (_, index) => ({
        dt_ms: 100,
        host: { Start: index === 0, Permit: false },
        status: { "Safety.Permit": false, "Host.Permit": false },
      })),
  },
];

/** 格式化阻塞观测值：缺失或 null 时显示 "未知"（G-04）。 */
export function formatObservedValue(observed: unknown): string {
  if (observed === null || observed === undefined) return "未知";
  return String(observed);
}

/** 比较前后两次回放轨迹，返回首个行为差异的扫描索引（无差异返回 -1）。 */
export function findFirstReplayDivergence(
  beforeTrace: ReadonlyArray<{ stations?: unknown; links?: unknown; main?: unknown }>,
  afterTrace: ReadonlyArray<{ stations?: unknown; links?: unknown; main?: unknown }>,
): number {
  const length = Math.max(beforeTrace.length, afterTrace.length);
  for (let index = 0; index < length; index += 1) {
    const a = beforeTrace[index];
    const b = afterTrace[index];
    if (!a || !b) return index;
    if (
      JSON.stringify(a.stations) !== JSON.stringify(b.stations) ||
      JSON.stringify(a.links ?? {}) !== JSON.stringify(b.links ?? {}) ||
      JSON.stringify(a.main ?? {}) !== JSON.stringify(b.main ?? {})
    ) {
      return index;
    }
  }
  return -1;
}

export interface BlueprintReplayPanelProps {
  project: BlueprintRecord;
  conversation: BlueprintConversation | null;
  proposal: BlueprintProposal | null;
  busy: boolean;
  replays: ReplayComparePayload | null;
  scanIndex: number;
  canReturnOrigin: boolean;
  onScanIndexChange: (index: number) => void;
  onReplaysChange: (result: ReplayComparePayload | null) => void;
  onLocateStep: (station: string, step: number) => void;
  onLocateProvider: (provider: ReplayProviderRef) => void;
  onReturnOrigin: () => void;
  onError: (message: string) => void;
}

export function BlueprintReplayPanel({
  project,
  conversation,
  proposal,
  busy,
  replays,
  scanIndex,
  canReturnOrigin,
  onScanIndexChange,
  onReplaysChange,
  onLocateStep,
  onLocateProvider,
  onReturnOrigin,
  onError,
}: BlueprintReplayPanelProps) {
  const defaultPreset =
    project.source === "kuka" ? REPLAY_PRESETS[1] : REPLAY_PRESETS[2];
  const [presetId, setPresetId] = useState(defaultPreset.id);
  const [scenarioName, setScenarioName] = useState(defaultPreset.name);
  const [scanText, setScanText] = useState(() => JSON.stringify(defaultPreset.scans(), null, 2));
  const [running, setRunning] = useState(false);

  useEffect(() => {
    const next = project.source === "kuka" ? REPLAY_PRESETS[1] : REPLAY_PRESETS[2];
    setPresetId(next.id);
    setScenarioName(next.name);
    setScanText(JSON.stringify(next.scans(), null, 2));
  }, [project.project_id, project.source]);

  async function importScans(file:File) {
    onError("");
    try{
      if(file.size>8*1024*1024) throw new Error("扫描文件请控制在 8 MB 以内");
      const raw=await file.text();
      const rows=JSON.parse(raw);
      if(!Array.isArray(rows)||!rows.length||rows.length>2000||rows.some(row=>!row || typeof row!=="object" || Array.isArray(row))) {
        throw new Error("请输入包含 1 至 2000 条扫描对象的 JSON 数组");
      }
      setScenarioName(file.name.replace(/\.json$/i,""));
      setScanText(raw);setPresetId("custom");onReplaysChange(null);onScanIndexChange(0);
    }catch(err){onError(err instanceof SyntaxError?"文件不是有效的扫描 JSON。请检查格式。":String(err))}
  }

  function applyPreset(id: string) {
    const found = REPLAY_PRESETS.find((item) => item.id === id);
    if (!found) return;
    setPresetId(found.id);
    setScenarioName(found.name);
    setScanText(JSON.stringify(found.scans(), null, 2));
  }

  async function runCompare() {
    if (running || busy) return;
    setRunning(true);
    onError("");
    try {
      const scans = JSON.parse(scanText) as Record<string, unknown>[];
      if (!Array.isArray(scans) || !scans.length || scans.length>2000) {
        throw new Error("回放输入需要包含 1 至 2000 次扫描的 JSON 数组");
      }
      const activeScenario = scenarioName.trim() || "自定义扫描场景";
      let payload: ReplayComparePayload | null = null;
      try {
        const res = await blueprintApi<
          Partial<ReplayComparePayload> & {
            base?: CellReplay & { trace: ReplayScanEntry[] };
            candidate?: CellReplay & { trace: ReplayScanEntry[] };
            comparison?: { first_diff_scan?: number; summary?: string };
          }
        >(
          project.project_id,
          "/replay/compare",
          "POST",
          {
            scans,
            base_hash: proposal?.base_hash || project.spec_hash,
            candidate_hash: proposal ? "" : project.spec_hash,
            station: "",
            scenario_name: activeScenario,
            conversation_id: conversation?.id || "",
            proposal_id: proposal?.proposal_id || "",
          },
        );
        const beforeRes = res?.before ?? res?.base;
        const afterRes = res?.after ?? res?.candidate;
        if (beforeRes && afterRes) {
          const rawFirstDiff =
            typeof res.first_diff_scan === "number"
              ? res.first_diff_scan
              : typeof res.comparison?.first_diff_scan === "number"
                ? res.comparison.first_diff_scan > 0
                  ? res.comparison.first_diff_scan - 1
                  : -1
                : undefined;
          const firstDiff =
            rawFirstDiff !== undefined
              ? rawFirstDiff
              : findFirstReplayDivergence(beforeRes.trace, afterRes.trace);
          payload = {
            ...res,
            before: beforeRes,
            after: afterRes,
            scenario_name: res.scenario_name || activeScenario,
            first_diff_scan: firstDiff,
          };
        }
      } catch (caught) {
        // 若后端暂未提供 /replay/compare 或返回 404/405，则回退到两次 /replay 调用
        if (!(caught instanceof GatewayError) || (caught.status !== 404 && caught.status !== 405)) {
          throw caught;
        }
      }

      if (!payload) {
        const body = { scans, station: "" };
        const before = project.spec_hash
          ? await blueprintApi<CellReplay & { trace: ReplayScanEntry[] }>(
              project.project_id,
              "/replay",
              "POST",
              body,
            )
          : null;
        const after =
          proposal && conversation
            ? await blueprintApi<CellReplay & { trace: ReplayScanEntry[] }>(
                project.project_id,
                "/replay",
                "POST",
                {
                  ...body,
                  conversation_id: conversation.id,
                  proposal_id: proposal.proposal_id,
                },
              )
            : before;
        if (!after) {
          throw new Error("请先生成可执行规格");
        }
        const base = before || after;
        const firstDiff = findFirstReplayDivergence(base.trace, after.trace);
        payload = {
          scenario_name: activeScenario,
          scenario_sha256: (after as { scenario_sha256?: string }).scenario_sha256,
          first_diff_scan: firstDiff,
          before: base,
          after,
        };
      }

      onReplaysChange(payload);
      const jumpIndex =
        typeof payload.first_diff_scan === "number" && payload.first_diff_scan >= 0
          ? payload.first_diff_scan
          : 0;
      onScanIndexChange(jumpIndex);
    } catch (caught) {
      onError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setRunning(false);
    }
  }

  const maxScan = replays ? Math.max(0, replays.after.trace.length - 1) : 0;
  const firstDiff =
    replays?.first_diff_scan ??
    (replays ? findFirstReplayDivergence(replays.before.trace, replays.after.trace) : -1);
  const hasCandidate = !!replays && (replays.after.spec_hash !== replays.before.spec_hash || firstDiff >= 0);
  const currentAfterScan = replays?.after.trace[scanIndex];
  const currentBeforeScan = replays?.before.trace[scanIndex];
  const short = (value?: string) => (value ? value.slice(0, 12) : "空白");

  return (
    <section className="bp-replay" aria-label="同输入回放">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "10px" }}>
        <div>
          <h2>同输入回放与行为差异</h2>
          <p>
            回放使用同一份工站规格，按主程序顺序逐站扫描。当前条件、预期/观测值与故障提示会同步标记到蓝图画布。
          </p>
        </div>
        {canReturnOrigin && (
          <button type="button" onClick={onReturnOrigin}>
            回到原处
          </button>
        )}
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", margin: "12px 0" }}>
        {REPLAY_PRESETS.map((preset) => (
          <button
            key={preset.id}
            type="button"
            aria-pressed={presetId === preset.id}
            className={presetId === preset.id ? "bp-primary" : undefined}
            onClick={() => applyPreset(preset.id)}
            title={preset.description}
          >
            {preset.name}
          </button>
        ))}
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 260px) 1fr", gap: "10px", alignItems: "end", marginBottom: "8px" }}>
        <label>
          场景名称
          <input
            aria-label="回放场景名称"
            value={scenarioName}
            onChange={(event) => {
              setPresetId("custom");
              setScenarioName(event.target.value);
            }}
          />
        </label>
        <span style={{ fontSize: "11px", color: "var(--bp-muted, #677469)" }}>
          {REPLAY_PRESETS.find((p) => p.id === presetId)?.description || "自定义 JSON 扫描序列"}
          <label className="bp-file-button">导入扫描记录
            <input type="file" hidden accept=".json" disabled={running||busy} onChange={e=>{
              const file=e.target.files?.[0];e.target.value="";
              if(file)void importScans(file);
            }}/>
          </label>
        </span>
      </div>

      <textarea
        aria-label="回放扫描输入"
        value={scanText}
        onChange={(event) => {
          setPresetId("custom");
          setScanText(event.target.value);
        }}
      />

      <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center" }}>
        <button
          type="button"
          className="bp-primary"
          disabled={busy || running}
          onClick={() => void runCompare()}
        >
          {running ? "回放中…" : proposal ? "回放已保存版与候选版" : "回放已保存版本"}
        </button>

        {replays && (
          <>
            {firstDiff >= 0 ? (
              <button
                type="button"
                onClick={() => onScanIndexChange(firstDiff)}
              >
                跳至首个行为差异（扫描 #{firstDiff + 1}）
              </button>
            ) : (
              <span style={{ fontSize: "12px", color: "var(--bp-muted, #677469)" }}>
                {hasCandidate?"前后版本全扫描轨迹一致":"已完成单版本回放，未与其他版本比较"}
              </span>
            )}
          </>
        )}
      </div>

      {replays && (
        <div style={{ marginTop: "14px" }}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center", fontSize: "12px" }}>
            <strong>场景：{replays.scenario_name || scenarioName}</strong>
            <span>当前版本 {short(replays.before.spec_hash)}</span>
            {hasCandidate&&<span>候选版本 {short(replays.after.spec_hash)}</span>}
            {replays.scenario_sha256 && <code>场景指纹 {short(replays.scenario_sha256)}</code>}
            <span>
              扫描 {scanIndex + 1} / {replays.after.trace.length}
            </span>
          </div>

          <div style={{ display: "flex", gap: "8px", alignItems: "center", margin: "10px 0" }}>
            <button
              type="button"
              disabled={scanIndex <= 0}
              onClick={() => onScanIndexChange(Math.max(0, scanIndex - 1))}
            >
              上一扫描
            </button>
            <input
              aria-label="扫描位置"
              type="range"
              min={0}
              max={maxScan}
              value={scanIndex}
              style={{ flex: 1, accentColor: "var(--bp-green, #355b43)" }}
              onChange={(event) => onScanIndexChange(Number(event.target.value))}
            />
            <button
              type="button"
              disabled={scanIndex >= maxScan}
              onClick={() => onScanIndexChange(Math.min(maxScan, scanIndex + 1))}
            >
              下一扫描
            </button>
          </div>

          <div className="bp-card">
            <button type="button" onClick={()=>onScanIndexChange(maxScan)}>查看最后一次扫描</button>
            <strong>　结束时的设备状态</strong>
            <CaptureQuality frame={replays.after.trace[maxScan]} onJump={n=>onScanIndexChange(n-1)}/>
            {Object.entries(replays.after.trace[maxScan]?.stations||{}).map(([id,state])=>{
              const last=state as ReplayStationState;
              const condition=last.condition;
              return <p key={id}>{project.project.stations.find(s=>s.station===id)?.name||id} · 第 {last.step} 步 {last.name}
                {last.alarm?" · 报警 "+last.alarm:""}
                {condition?.expression && condition.kind!=="guards" && condition.kind!=="when" && condition.step===last.step ?
                  " · "+(condition.observed==null?"缺测":condition.observed===true?"已满足":"等待")+" · "+condition.expression:""}
              </p>
            })}
          </div>
          {(currentBeforeScan?.main || currentAfterScan?.main || currentAfterScan?.links) && (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
                gap: "10px",
                marginBottom: "10px",
                padding: "10px",
                border: "1px solid var(--bp-line, #cbd3c8)",
                background: "#fffefa",
                fontSize: "11px",
              }}
            >
              <div>
                <strong>主程序输出 (main)</strong>
                <div>
                  当前版：o_iStep={String(currentBeforeScan?.main?.o_iStep ?? "—")} · o_bFault=
                  {String(currentBeforeScan?.main?.o_bFault ?? "—")}
                </div>
                {hasCandidate&&<div>
                  候选版：o_iStep={String(currentAfterScan?.main?.o_iStep ?? "—")} · o_bFault=
                  {String(currentAfterScan?.main?.o_bFault ?? "—")}
                </div>}
              </div>
              <div>
                <strong>站间连线状态 (links)</strong>
                <div>
                  {currentAfterScan?.links && Object.keys(currentAfterScan.links).length > 0
                    ? Object.entries(currentAfterScan.links)
                        .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
                        .join(" · ")
                    : "无跨站信号变化"}
                </div>
              </div>
            </div>
          )}

          <div className="bp-replay__compare">
            {([
              { label: "当前版本", data: replays.before, entry: currentBeforeScan },
              { label: "候选版本", data: replays.after, entry: currentAfterScan },
            ] as const).slice(0,hasCandidate?2:1).map((side, index) => (
              <article key={index}>
                <h3>
                  {side.label} · <code>{short(side.data.spec_hash)}</code>
                </h3>
                {Object.entries(side.entry?.stations || {}).map(([sid, state]) => {
                  const expectedLabel =
                    state.condition?.expected !== undefined
                      ? String(state.condition.expected)
                      : "true";
                  const observedLabel = state.condition
                    ? formatObservedValue(state.condition.observed)
                    : "";
                  const portEntries = Object.entries(state.ports || {});
                  return (
                    <div key={sid}>
                      <strong>
                        {project.project?.stations?.find(st => st.station === sid)?.name || "工站"}（{sid}） · 步骤 {state.step} · {state.name}
                      </strong>
                      <span>状态：{({idle:"空闲",running:"运行中",fault:"故障"} as Record<string,string>)[state.state] || state.state}</span>
                      {state.alarm && <span style={{ color: "#8d3c2e" }}>报警：{state.alarm}</span>}
                      {portEntries.length > 0 && (
                        <p style={{ color: "var(--bp-muted, #677469)" }}>
                          端口：{portEntries.map(([p, v]) => `${p}=${JSON.stringify(v)}`).join(" · ")}
                        </p>
                      )}
                      {state.condition && (
                        <p>
                          {state.condition.kind==="guards"?"保护条件":state.condition.kind==="when"?"分支条件":"等待条件"}（步骤 {state.condition.step}）　
                          <code>{state.condition.expression}</code> · 预期 {expectedLabel} · 观测{" "}
                          <strong>{observedLabel}</strong>
                          {state.condition.missing && state.condition.missing.length > 0 && (
                            <span> · 缺失：{state.condition.missing.join("、")}</span>
                          )}
                          {state.condition.providers && state.condition.providers.length > 0 && (
                            <span style={{ display: "inline-flex", flexWrap: "wrap", gap: "4px", marginLeft: "6px" }}>
                              {state.condition.providers.map((provider, pIdx) => (
                                <button
                                  key={`${provider.endpoint}:${pIdx}`}
                                  type="button"
                                  style={{ padding: "1px 6px", fontSize: "10px" }}
                                  onClick={() => onLocateProvider(provider)}
                                  title={`追踪提供端 ${provider.source}`}
                                >
                                  追踪来源：{provider.endpoint} ← {provider.source}
                                </button>
                              ))}
                            </span>
                          )}
                        </p>
                      )}
                      <button
                        type="button"
                        onClick={() => onLocateStep(sid, state.step)}
                      >
                        定位图中步骤
                      </button>
                    </div>
                  );
                })}
              </article>
            ))}
          </div>

          <details>
            <summary>完整回放证据（{replays.scenario_name || scenarioName}）</summary>
            <pre>{JSON.stringify(replays, null, 2)}</pre>
          </details>
        </div>
      )}
    </section>
  );
}
