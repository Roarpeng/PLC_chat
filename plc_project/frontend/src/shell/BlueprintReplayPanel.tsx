import { useEffect, useMemo, useState } from "react";
import { CaptureQuality } from "./CaptureQuality";
import { GatewayError } from "../lib/plcGateway";
import {
  blueprintApi,
  kukaScans,
  type BlueprintConversation,
  type BlueprintProject,
  type BlueprintProposal,
  type BlueprintRecord,
  type CellReplay,
  type ConditionTree,
  type ReplayCompareResponse,
} from "../state/stationWorkspace";

export interface ReplayProviderRef {
  reference: string;
  source: string;
  endpoint: string;
}

export interface ReplayConditionState {
  kind?: string;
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
  unit?: { mode?: number; state?: number; mode_name?: string; state_name?: string };
}

export interface HandshakeViolation {
  scan: number;
  handshake?: string;
  station?: string;
  code?: string;
  message: string;
}

export interface PackMLUnitSnapshot {
  mode?: number;
  state?: number;
  mode_name?: string;
  state_name?: string;
  changed?: boolean;
  transition_count?: number;
}

export interface ReplayScanEntry {
  scan: number;
  dt_ms?: number;
  stations: Record<string, ReplayStationState>;
  links?: Record<string, unknown>;
  units?: Record<string, PackMLUnitSnapshot>;
  host?: {
    cmd?: Record<string, unknown>;
    status?: Record<string, unknown>;
  };
  handshakes?: Record<
    string,
    {
      state?: string;
      request?: boolean;
      ack?: boolean;
      transactions?: number;
      violations?: HandshakeViolation[];
    }
  >;
  main?: {
    o_bFault?: boolean;
    o_iStep?: number;
    [key: string]: unknown;
  };
}

export interface ReplayComparePayload extends Omit<ReplayCompareResponse, "before" | "after"> {
  scenario_sha256?: string;
  before: CellReplay & {
    trace: ReplayScanEntry[];
    handshake_violations?: HandshakeViolation[];
    units?: Record<string, PackMLUnitSnapshot>;
  };
  after: CellReplay & {
    trace: ReplayScanEntry[];
    handshake_violations?: HandshakeViolation[];
    units?: Record<string, PackMLUnitSnapshot>;
  };
}

export interface ReplayPreset {
  id: string;
  name: string;
  description: string;
  scans: () => Record<string, unknown>[];
}

export interface SavedReplayItem {
  replay_id: string;
  created_at?: string;
  scenario_name?: string;
  scenario_sha256?: string;
  kind?: string;
  spec_hash?: string;
  base_spec_hash?: string;
  candidate_spec_hash?: string;
  trace?: ReplayScanEntry[];
  base?: CellReplay & { trace: ReplayScanEntry[]; handshake_violations?: HandshakeViolation[]; units?: Record<string, PackMLUnitSnapshot> };
  candidate?: CellReplay & { trace: ReplayScanEntry[]; handshake_violations?: HandshakeViolation[]; units?: Record<string, PackMLUnitSnapshot> };
  handshake_violations?: HandshakeViolation[];
  units?: Record<string, PackMLUnitSnapshot>;
  final?: CellReplay["final"];
  project_id?: string;
}

const PACKML_MODES: Record<number, string> = {
  1: "Production",
  2: "Maintenance",
  3: "Manual",
};

const PACKML_STATES: Record<number, string> = {
  1: "Clearing",
  2: "Stopped",
  3: "Starting",
  4: "Idle",
  5: "Suspended",
  6: "Execute",
  7: "Stopping",
  8: "Aborting",
  9: "Aborted",
  10: "Holding",
  11: "Held",
  12: "Unholding",
  13: "Suspending",
  14: "Unsuspending",
  15: "Resetting",
  16: "Completing",
  17: "Complete",
};

function formatPackMLUnit(uid: string, unit: PackMLUnitSnapshot): string {
  const modeLabel = unit.mode_name || (unit.mode != null ? PACKML_MODES[unit.mode] || `M${unit.mode}` : "");
  const stateLabel = unit.state_name || (unit.state != null ? PACKML_STATES[unit.state] || `S${unit.state}` : "");
  return `${uid}: ${[modeLabel, stateLabel].filter(Boolean).join(" / ") || "未知"}`;
}

function extractRefAssignments(
  node: ConditionTree | undefined,
  desired: boolean,
  out: Record<string, unknown>,
) {
  if (!node) return;
  if (node[0] === "un" && node[1] === "NOT") {
    extractRefAssignments(node[2], !desired, out);
    return;
  }
  if (node[0] === "ref") {
    const idx = node[2] && node[2][0] === "lit" ? `[${node[2][1]}]` : "";
    const key = `${node[1]}${idx}${node[3] ? `.${node[3]}` : ""}`;
    if (!key.startsWith("Port.") && !key.startsWith("Host.") && !key.startsWith("Param.") && !key.startsWith("Alarm.")) {
      out[key] = desired;
    }
    return;
  }
  if (node[0] === "bin") {
    if (node[1] === "AND") {
      extractRefAssignments(node[2], desired, out);
      extractRefAssignments(node[3], desired, out);
    } else if (node[1] === "OR") {
      extractRefAssignments(node[2], desired, out);
    }
  }
}

function extractTextConditionAssignments(
  expression: string | undefined,
  desired: boolean,
  out: Record<string, unknown>,
) {
  if (!expression) return;
  const regex = /\b(NOT\s+)?([A-Za-z_]\w*(?:\[\d+\])?)\.([A-Za-z_]\w*)\b/g;
  for (const match of expression.matchAll(regex)) {
    const negated = Boolean(match[1]);
    const prefix = match[2];
    const member = match[3];
    if (prefix === "Port" || prefix === "Host" || prefix === "Param" || prefix === "Alarm") continue;
    const key = `${prefix}.${member}`;
    if (!(key in out)) {
      out[key] = negated ? !desired : desired;
    }
  }
}

/** 从工程结构中提取可用於扫描构造器的 Host / Status 信号清单。 */
export function collectProjectSignalKeys(projectData: BlueprintProject | undefined): {
  hostKeys: string[];
  statusKeys: string[];
} {
  const hostSet = new Set<string>(["Start", "Cancel", "Reset"]);
  const statusSet = new Set<string>();
  if (!projectData) return { hostKeys: [...hostSet], statusKeys: [] };

  const hostObj = projectData.host as { cmds?: Record<string, unknown>; status?: Record<string, unknown> } | undefined;
  for (const cmd of Object.keys(hostObj?.cmds || {})) hostSet.add(cmd);

  for (const st of projectData.stations || []) {
    if (st.reserved) continue;
    for (const [devKey, dev] of Object.entries(st.devices || {})) {
      const count = dev.count && dev.count > 1 ? dev.count : 1;
      const keysFor = (prefix: string) => {
        if (dev.driver === "digital_sensor") return [`${prefix}.Active`];
        if (dev.driver === "actuator_2pos") return [`${prefix}.AtA`, `${prefix}.AtB`];
        if (dev.driver === "dock") return [`${prefix}.Opened`, `${prefix}.Closed`, `${prefix}.ToolPresent`];
        if (dev.driver === "robot_job") return [`${prefix}.CanAccept`, `${prefix}.Running`, `${prefix}.ToolRun`, `${prefix}.Done`];
        if (dev.driver === "tool_id") return [`${prefix}.Valid`, `${prefix}.ToolNo`];
        if (dev.driver === "analog_in") return [`${prefix}.Valid`, `${prefix}.Value`];
        if (dev.driver === "battery_mon") return [`${prefix}.LowPulse`, `${prefix}.Remaining`];
        if (dev.driver === "servo_axis" || dev.driver === "process_device") return [`${prefix}.Ready`, `${prefix}.Done`];
        return [`${prefix}.Active`];
      };
      for (let i = 1; i <= count; i += 1) {
        const prefix = dev.count && dev.count > 1 ? `${devKey}[${i}]` : devKey;
        for (const k of keysFor(prefix)) statusSet.add(k);
      }
    }
    const exps = [
      ...st.steps.flatMap((s) => [s.wait, ...(s.when || []).map((w) => w.if)]),
      ...(st.guards || []).map((g) => g.if),
    ];
    for (const exp of exps) {
      if (!exp) continue;
      for (const m of exp.matchAll(/\b([A-Za-z_]\w*(?:\[\d+\])?)\.([A-Za-z_]\w*)\b/g)) {
        const prefix = m[1];
        const member = m[2];
        if (prefix === "Host") hostSet.add(member);
        else if (prefix !== "Port" && prefix !== "Param" && prefix !== "Alarm") {
          statusSet.add(`${prefix}.${member}`);
        }
      }
    }
  }
  return { hostKeys: [...hostSet], statusKeys: [...statusSet] };
}

/** 基于当前工程工站、设备、等待条件与守卫，动态生成项目感知仿真预设。 */
export function buildReplayPresets(project: BlueprintRecord): ReplayPreset[] {
  const presets: ReplayPreset[] = [];
  if (project.source === "kuka") {
    presets.push(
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
    );
  }

  const pData = project.project;
  const activeStations = (pData?.stations || []).filter((s) => !s.reserved);
  const { hostKeys, statusKeys } = collectProjectSignalKeys(pData);
  const baseStatus: Record<string, unknown> = {};
  const hostDefaults: Record<string, unknown> = {};

  if (hostKeys.includes("TaskNo")) hostDefaults.TaskNo = 1;
  if (hostKeys.includes("ToolNo")) hostDefaults.ToolNo = 1;
  if (hostKeys.includes("JobNo")) hostDefaults.JobNo = 1;

  for (const key of statusKeys) {
    if (key.endsWith(".ToolNo")) baseStatus[key] = 1;
    else if (key.endsWith(".Remaining") || key.endsWith(".Value")) baseStatus[key] = 100;
    else if (key.endsWith(".LowPulse") || key.endsWith(".Error") || key.endsWith(".Fault")) baseStatus[key] = false;
    else baseStatus[key] = true;
  }

  let totalSteps = 0;
  let firstBlockingKey: string | null = null;
  let firstBlockingFailValue: unknown = false;
  let firstTimeoutMs = 2000;

  for (const st of activeStations) {
    totalSteps += st.steps.length;
    for (const guard of st.guards || []) {
      const tree = st.condition_trees?.[guard.if];
      if (tree) extractRefAssignments(tree, false, baseStatus);
      else extractTextConditionAssignments(guard.if, false, baseStatus);
    }
    for (const step of st.steps) {
      if (step.step === st.fault_step || step.step === st.stop_step) continue;
      if (step.wait) {
        const beforeKeys = new Set(Object.keys(baseStatus));
        const waitMap: Record<string, unknown> = {};
        const tree = st.condition_trees?.[step.wait];
        if (tree) extractRefAssignments(tree, true, waitMap);
        else extractTextConditionAssignments(step.wait, true, waitMap);
        for (const [k, v] of Object.entries(waitMap)) {
          if (!beforeKeys.has(k) || typeof baseStatus[k] !== typeof v) {
            baseStatus[k] = v;
          }
          if (!firstBlockingKey) {
            firstBlockingKey = k;
            firstBlockingFailValue = typeof v === "boolean" ? !v : 0;
            if (step.timeout_ms && step.timeout_ms > 0) firstTimeoutMs = step.timeout_ms;
          }
        }
      }
    }
  }

  const cycleLength = Math.max(18, Math.min(40, totalSteps * 2 + 8));
  const titleLabel = pData?.title || project.name || "当前工程";

  presets.push({
    id: "project-full-cycle",
    name: `${titleLabel} · 全周期仿真运行`,
    description: `自动满足 ${activeStations.length} 个工站的传感器/执行器就绪条件并保持安全守卫正常，验证完整节拍`,
    scans: () =>
      Array.from({ length: cycleLength }, (_, index) => ({
        dt_ms: 100,
        host: { Start: index === 0, ...hostDefaults },
        status: { ...baseStatus },
      })),
  });

  presets.push({
    id: "project-double-handoff",
    name: "连续两次启动与握手交接",
    description: "第 1 与第 11 次扫描连续发起 Start，核对请求与回执复位时序",
    scans: () =>
      Array.from({ length: Math.max(20, cycleLength) }, (_, index) => ({
        dt_ms: 100,
        host: { Start: index === 0 || index === 10, ...hostDefaults },
        status: { ...baseStatus },
      })),
  });

  const faultScanCount = Math.max(15, Math.min(45, Math.ceil((firstTimeoutMs + 400) / 200)));
  presets.push({
    id: "project-timeout-fault",
    name: firstBlockingKey ? `阻塞超时演练（${firstBlockingKey} 未到位）` : "条件阻塞超时与故障演练",
    description: firstBlockingKey
      ? `保持 ${firstBlockingKey}=${String(firstBlockingFailValue)}，持续 ${faultScanCount * 200} ms 以触发工站超时/报警路径`
      : "保持主控许可未就绪，核对工站等待阻塞与超时处理路径",
    scans: () => {
      const blockedStatus = { ...baseStatus };
      if (firstBlockingKey) {
        blockedStatus[firstBlockingKey] = firstBlockingFailValue;
      } else {
        blockedStatus["Safety.Permit"] = false;
      }
      return Array.from({ length: faultScanCount }, (_, index) => ({
        dt_ms: 200,
        host: { Start: index === 0, ...(firstBlockingKey ? hostDefaults : { ...hostDefaults, Permit: false }) },
        status: blockedStatus,
      }));
    },
  });

  return presets;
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
  onOpenWaveform?: () => void;
}

function defaultPresetFor(project: BlueprintRecord, presets: ReplayPreset[]): ReplayPreset {
  if (project.source === "kuka") {
    return presets.find((p) => p.id === "kuka-swap-jitter") || presets[0];
  }
  return presets[0];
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
  onOpenWaveform,
}: BlueprintReplayPanelProps) {
  const presets = useMemo(() => buildReplayPresets(project), [project]);
  const initialPreset = defaultPresetFor(project, presets);
  const [presetId, setPresetId] = useState(initialPreset.id);
  const [scenarioName, setScenarioName] = useState(initialPreset.name);
  const [scanText, setScanText] = useState(() => JSON.stringify(initialPreset.scans(), null, 2));
  const [running, setRunning] = useState(false);
  const [savedReplays, setSavedReplays] = useState<SavedReplayItem[]>([]);
  const [selectedHistoryId, setSelectedHistoryId] = useState("");
  const [builderTarget, setBuilderTarget] = useState<"all" | number>(0);
  const [customStatusKey, setCustomStatusKey] = useState("");

  useEffect(() => {
    const next = defaultPresetFor(project, presets);
    setPresetId(next.id);
    setScenarioName(next.name);
    setScanText(JSON.stringify(next.scans(), null, 2));
    setBuilderTarget(0);
  }, [project.project_id, project.source, project.spec_hash]);

  async function refreshHistory() {
    try {
      const res = await blueprintApi<{ replays?: SavedReplayItem[] } | SavedReplayItem[]>(
        project.project_id,
        "/replays",
      );
      const list = Array.isArray(res) ? res : Array.isArray(res?.replays) ? res.replays : [];
      setSavedReplays(list);
    } catch {
      // 离线/测试未提供 /replays 时静默保留空列表
    }
  }

  useEffect(() => {
    let active = true;
    blueprintApi<{ replays?: SavedReplayItem[] } | SavedReplayItem[]>(project.project_id, "/replays")
      .then((res) => {
        if (!active) return;
        const list = Array.isArray(res) ? res : Array.isArray(res?.replays) ? res.replays : [];
        setSavedReplays(list);
      })
      .catch(() => {
        if (active) setSavedReplays([]);
      });
    return () => {
      active = false;
    };
  }, [project.project_id]);

  const parsedScans = useMemo(() => {
    try {
      const rows = JSON.parse(scanText);
      if (Array.isArray(rows) && rows.every((r) => r && typeof r === "object" && !Array.isArray(r))) {
        return rows as { dt_ms?: number; host?: Record<string, unknown>; status?: Record<string, unknown>; [k: string]: unknown }[];
      }
    } catch {
      // ignore invalid JSON while user is typing
    }
    return null;
  }, [scanText]);

  const { hostKeys, statusKeys } = useMemo(() => {
    const base = collectProjectSignalKeys(project.project);
    const hSet = new Set(base.hostKeys);
    const sSet = new Set(base.statusKeys);
    for (const row of parsedScans || []) {
      for (const k of Object.keys(row.host || {})) hSet.add(k);
      for (const k of Object.keys(row.status || {})) sSet.add(k);
    }
    return { hostKeys: [...hSet], statusKeys: [...sSet] };
  }, [project.project, parsedScans]);

  function mutateScans(
    mutator: (row: { dt_ms?: number; host?: Record<string, unknown>; status?: Record<string, unknown> }) => Record<string, unknown>,
  ) {
    if (!parsedScans || !parsedScans.length) return;
    const next = parsedScans.map((row, idx) =>
      builderTarget === "all" || builderTarget === idx ? mutator(row) : row,
    );
    setPresetId("custom");
    setScanText(JSON.stringify(next, null, 2));
  }

  function loadSavedReplay(replayId: string) {
    setSelectedHistoryId(replayId);
    const item = savedReplays.find((r) => r.replay_id === replayId);
    if (!item) return;
    const rawBefore = item.base ?? (item as unknown as CellReplay & { trace: ReplayScanEntry[] });
    const rawAfter = item.candidate ?? rawBefore;
    if (!rawAfter?.trace?.length) return;
    const before = {
      ...rawBefore,
      project_id: rawBefore.project_id || project.project_id,
      spec_hash: rawBefore.spec_hash || item.base_spec_hash || project.spec_hash,
    };
    const after = {
      ...rawAfter,
      project_id: rawAfter.project_id || project.project_id,
      spec_hash: rawAfter.spec_hash || item.candidate_spec_hash || before.spec_hash,
    };
    const firstDiff = findFirstReplayDivergence(before.trace, after.trace);
    onReplaysChange({
      scenario_name: item.scenario_name || `历史回放 ${replayId.slice(0, 8)}`,
      scenario_sha256: item.scenario_sha256,
      first_diff_scan: firstDiff,
      before,
      after,
    });
    onScanIndexChange(firstDiff >= 0 ? firstDiff : 0);
  }

  async function importScans(file: File) {
    onError("");
    try {
      if (file.size > 8 * 1024 * 1024) throw new Error("扫描文件请控制在 8 MB 以内");
      const raw = await file.text();
      const rows = JSON.parse(raw);
      if (
        !Array.isArray(rows) ||
        !rows.length ||
        rows.length > 2000 ||
        rows.some((row) => !row || typeof row !== "object" || Array.isArray(row))
      ) {
        throw new Error("请输入包含 1 至 2000 条扫描对象的 JSON 数组");
      }
      setScenarioName(file.name.replace(/\.json$/i, ""));
      setScanText(raw);
      setPresetId("custom");
      onReplaysChange(null);
      onScanIndexChange(0);
    } catch (err) {
      onError(err instanceof SyntaxError ? "文件不是有效的扫描 JSON。请检查格式。" : String(err));
    }
  }

  function applyPreset(id: string) {
    const found = presets.find((item) => item.id === id);
    if (!found) return;
    setPresetId(found.id);
    setScenarioName(found.name);
    setScanText(JSON.stringify(found.scans(), null, 2));
    setBuilderTarget(0);
  }

  async function runCompare() {
    if (running || busy) return;
    setRunning(true);
    onError("");
    try {
      const scans = JSON.parse(scanText) as Record<string, unknown>[];
      if (!Array.isArray(scans) || !scans.length || scans.length > 2000) {
        throw new Error("回放输入需要包含 1 至 2000 次扫描的 JSON 数组");
      }
      const activeScenario = scenarioName.trim() || "自定义扫描场景";
      let payload: ReplayComparePayload | null = null;
      try {
        const res = await blueprintApi<
          Partial<ReplayComparePayload> & {
            base?: CellReplay & { trace: ReplayScanEntry[]; handshake_violations?: HandshakeViolation[]; units?: Record<string, PackMLUnitSnapshot> };
            candidate?: CellReplay & { trace: ReplayScanEntry[]; handshake_violations?: HandshakeViolation[]; units?: Record<string, PackMLUnitSnapshot> };
            comparison?: { first_diff_scan?: number; summary?: string };
          }
        >(project.project_id, "/replay/compare", "POST", {
          scans,
          base_hash: proposal?.base_hash || project.spec_hash,
          candidate_hash: proposal ? "" : project.spec_hash,
          station: "",
          scenario_name: activeScenario,
          conversation_id: conversation?.id || "",
          proposal_id: proposal?.proposal_id || "",
        });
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
      void refreshHistory();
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
  const activeBuilderRow =
    parsedScans && parsedScans.length
      ? parsedScans[builderTarget === "all" ? 0 : Math.min(builderTarget, parsedScans.length - 1)]
      : null;

  const afterViolations = replays?.after.handshake_violations;
  const afterUnits = currentAfterScan?.units || replays?.after.units;
  const hostStatusEntries = Object.entries(currentAfterScan?.host?.status || {});
  const hostCmdEntries = Object.entries(currentAfterScan?.host?.cmd || {});

  return (
    <section className="bp-replay" aria-label="同输入回放">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "10px" }}>
        <div>
          <h2>同输入回放与行为差异</h2>
          <p>
            回放使用同一份工站规格，按主程序顺序逐站扫描。当前条件、预期/观测值与故障提示会同步标记到蓝图画布。
          </p>
        </div>
        <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
          {onOpenWaveform && (
            <button type="button" onClick={onOpenWaveform}>
              打开单站波形与对比 ↗
            </button>
          )}
          {canReturnOrigin && (
            <button type="button" onClick={onReturnOrigin}>
              回到原处
            </button>
          )}
        </div>
      </div>

      {savedReplays.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center", margin: "8px 0" }}>
          <label style={{ fontSize: "12px" }}>
            已保存回放历史（{savedReplays.length}）{" "}
            <select
              aria-label="已保存回放历史"
              value={selectedHistoryId}
              onChange={(e) => loadSavedReplay(e.target.value)}
            >
              <option value="">选择历史回放直接查看…</option>
              {savedReplays.map((item) => (
                <option key={item.replay_id} value={item.replay_id}>
                  {item.scenario_name || item.replay_id.slice(0, 8)} ·{" "}
                  {(item.candidate?.trace || item.base?.trace || item.trace || []).length} 扫描 ·{" "}
                  {item.replay_id.slice(0, 6)}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}

      <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", margin: "12px 0" }}>
        {presets.map((preset) => (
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
          {presets.find((p) => p.id === presetId)?.description || "自定义 JSON 扫描序列"}
          <label className="bp-file-button">
            导入扫描记录
            <input
              type="file"
              hidden
              accept=".json"
              disabled={running || busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void importScans(file);
              }}
            />
          </label>
        </span>
      </div>

      <details className="bp-card" style={{ marginBottom: "8px" }}>
        <summary>交互式扫描信号构造器（{parsedScans ? `${parsedScans.length} 次扫描` : "JSON 语法待修正"}）</summary>
        {parsedScans && activeBuilderRow ? (
          <div style={{ display: "grid", gap: "10px", marginTop: "8px" }}>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" }}>
              <label>
                编辑目标帧{" "}
                <select
                  aria-label="扫描构造器目标帧"
                  value={builderTarget === "all" ? "all" : String(Math.min(builderTarget, parsedScans.length - 1))}
                  onChange={(e) => setBuilderTarget(e.target.value === "all" ? "all" : Number(e.target.value))}
                >
                  <option value="all">全部扫描 ({parsedScans.length})</option>
                  {parsedScans.map((_, idx) => (
                    <option key={idx} value={idx}>
                      第 {idx + 1} 次扫描
                    </option>
                  ))}
                </select>
              </label>
              <label>
                dt_ms{" "}
                <input
                  type="number"
                  min={1}
                  max={10000}
                  style={{ width: 84 }}
                  value={Number(activeBuilderRow.dt_ms ?? 100)}
                  onChange={(e) => {
                    const dt = Math.max(1, Number(e.target.value) || 100);
                    mutateScans((row) => ({ ...row, dt_ms: dt }));
                  }}
                />
              </label>
              <button
                type="button"
                onClick={() => {
                  const last = parsedScans[parsedScans.length - 1];
                  const next = [...parsedScans, JSON.parse(JSON.stringify(last))];
                  setPresetId("custom");
                  setScanText(JSON.stringify(next, null, 2));
                }}
              >
                + 复制末帧
              </button>
            </div>

            <div>
              <strong style={{ fontSize: "12px" }}>上位机指令 (host)</strong>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "4px" }}>
                {hostKeys.map((key) => {
                  const val = activeBuilderRow.host?.[key];
                  const isNumeric = typeof val === "number" || /No$/i.test(key);
                  if (isNumeric) {
                    return (
                      <label key={key} style={{ fontSize: "12px", display: "inline-flex", alignItems: "center", gap: 4 }}>
                        {key}
                        <input
                          type="number"
                          style={{ width: 64 }}
                          value={typeof val === "number" ? val : 0}
                          onChange={(e) => {
                            const num = Number(e.target.value) || 0;
                            mutateScans((row) => ({ ...row, host: { ...(row.host || {}), [key]: num } }));
                          }}
                        />
                      </label>
                    );
                  }
                  const checked = Boolean(val);
                  return (
                    <label key={key} style={{ fontSize: "12px", display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) =>
                          mutateScans((row) => ({
                            ...row,
                            host: { ...(row.host || {}), [key]: e.target.checked },
                          }))
                        }
                      />
                      host.{key}
                    </label>
                  );
                })}
              </div>
            </div>

            <div>
              <strong style={{ fontSize: "12px" }}>设备与状态输入 (status)</strong>
              <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", marginTop: "4px" }}>
                {statusKeys.map((key) => {
                  const val = activeBuilderRow.status?.[key];
                  const isNumeric = typeof val === "number";
                  if (isNumeric) {
                    return (
                      <label key={key} style={{ fontSize: "12px", display: "inline-flex", alignItems: "center", gap: 4 }}>
                        {key}
                        <input
                          type="number"
                          style={{ width: 80 }}
                          value={val}
                          onChange={(e) => {
                            const num = Number(e.target.value) || 0;
                            mutateScans((row) => ({ ...row, status: { ...(row.status || {}), [key]: num } }));
                          }}
                        />
                      </label>
                    );
                  }
                  const checked = Boolean(val);
                  return (
                    <label key={key} style={{ fontSize: "12px", display: "inline-flex", alignItems: "center", gap: 4 }}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) =>
                          mutateScans((row) => ({
                            ...row,
                            status: { ...(row.status || {}), [key]: e.target.checked },
                          }))
                        }
                      />
                      {key}
                    </label>
                  );
                })}
              </div>
              <div style={{ display: "flex", gap: "6px", marginTop: "6px", alignItems: "center" }}>
                <input
                  type="text"
                  aria-label="新增状态信号键"
                  placeholder="自定义信号键，如 PhotoSen.Active"
                  value={customStatusKey}
                  onChange={(e) => setCustomStatusKey(e.target.value)}
                />
                <button
                  type="button"
                  disabled={!customStatusKey.trim()}
                  onClick={() => {
                    const key = customStatusKey.trim();
                    if (!key) return;
                    mutateScans((row) => ({ ...row, status: { ...(row.status || {}), [key]: true } }));
                    setCustomStatusKey("");
                  }}
                >
                  添加并置 1
                </button>
              </div>
            </div>
          </div>
        ) : (
          <p className="bp-muted">请先修正下方 JSON 数组语法后再使用图形构造器。</p>
        )}
      </details>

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
              <button type="button" onClick={() => onScanIndexChange(firstDiff)}>
                跳至首个行为差异（扫描 #{firstDiff + 1}）
              </button>
            ) : (
              <span style={{ fontSize: "12px", color: "var(--bp-muted, #677469)" }}>
                {hasCandidate ? "前后版本全扫描轨迹一致" : "已完成单版本回放，未与其他版本比较"}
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
            {hasCandidate && <span>候选版本 {short(replays.after.spec_hash)}</span>}
            {replays.scenario_sha256 && <code>场景指纹 {short(replays.scenario_sha256)}</code>}
            <span>
              扫描 {scanIndex + 1} / {replays.after.trace.length}
            </span>
            {Array.isArray(afterViolations) && (
              <span className={afterViolations.length > 0 ? "bp-pill bp-pill--danger" : "bp-pill bp-pill--ok"}>
                {afterViolations.length > 0
                  ? `握手违例 ${afterViolations.length} 次`
                  : "0 次握手违例"}
              </span>
            )}
          </div>

          {afterUnits && Object.keys(afterUnits).length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "8px" }} aria-label="PackML 单元状态">
              {Object.entries(afterUnits).map(([uid, unit]) => (
                <span key={uid} className="bp-badge">
                  PackML · {formatPackMLUnit(uid, unit)}
                </span>
              ))}
            </div>
          )}

          {Array.isArray(afterViolations) && afterViolations.length > 0 && (
            <div className="bp-alert-banner" role="alert" style={{ marginTop: "8px" }}>
              <strong>检测到握手协议违例（{afterViolations.length}）</strong>
              {afterViolations.map((v, i) => (
                <div key={i} style={{ display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap", marginTop: "4px" }}>
                  <span>{v.message}</span>
                  {v.scan > 0 && (
                    <button type="button" onClick={() => onScanIndexChange(Math.max(0, v.scan - 1))}>
                      跳至扫描 #{v.scan}
                    </button>
                  )}
                  {v.station && (
                    <button type="button" onClick={() => onLocateStep(v.station!, 0)}>
                      定位 {v.station}
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}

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
            <button type="button" onClick={() => onScanIndexChange(maxScan)}>
              查看最后一次扫描
            </button>
            <strong>　结束时的设备状态</strong>
            <CaptureQuality frame={replays.after.trace[maxScan]} onJump={(n) => onScanIndexChange(n - 1)} />
            {Object.entries(replays.after.trace[maxScan]?.stations || {}).map(([id, state]) => {
              const last = state as ReplayStationState;
              const condition = last.condition;
              return (
                <p key={id}>
                  {project.project.stations.find((s) => s.station === id)?.name || id} · 第 {last.step} 步 {last.name}
                  {last.alarm ? " · 报警 " + last.alarm : ""}
                  {condition?.expression && condition.kind !== "guards" && condition.kind !== "when" && condition.step === last.step
                    ? " · " +
                      (condition.observed == null ? "缺测" : condition.observed === true ? "已满足" : "等待") +
                      " · " +
                      condition.expression
                    : ""}
                </p>
              );
            })}
          </div>
          {(currentBeforeScan?.main || currentAfterScan?.main || currentAfterScan?.links || hostStatusEntries.length > 0 || hostCmdEntries.length > 0) && (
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
                {hasCandidate && (
                  <div>
                    候选版：o_iStep={String(currentAfterScan?.main?.o_iStep ?? "—")} · o_bFault=
                    {String(currentAfterScan?.main?.o_bFault ?? "—")}
                  </div>
                )}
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
              {(hostStatusEntries.length > 0 || hostCmdEntries.length > 0) && (
                <div>
                  <strong>上位机通信 (host.status / cmd)</strong>
                  {hostStatusEntries.length > 0 && (
                    <div>
                      状态：{hostStatusEntries.map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(" · ")}
                    </div>
                  )}
                  {hostCmdEntries.length > 0 && (
                    <div>
                      指令：{hostCmdEntries.map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(" · ")}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="bp-replay__compare">
            {(
              [
                { label: "当前版本", data: replays.before, entry: currentBeforeScan },
                { label: "候选版本", data: replays.after, entry: currentAfterScan },
              ] as const
            )
              .slice(0, hasCandidate ? 2 : 1)
              .map((side, index) => (
                <article key={index}>
                  <h3>
                    {side.label} · <code>{short(side.data.spec_hash)}</code>
                  </h3>
                  {Object.entries(side.entry?.stations || {}).map(([sid, state]) => {
                    const expectedLabel =
                      state.condition?.expected !== undefined ? String(state.condition.expected) : "true";
                    const observedLabel = state.condition ? formatObservedValue(state.condition.observed) : "";
                    const portEntries = Object.entries(state.ports || {});
                    return (
                      <div key={sid}>
                        <strong>
                          {project.project?.stations?.find((st) => st.station === sid)?.name || "工站"}（{sid}） · 步骤{" "}
                          {state.step} · {state.name}
                        </strong>
                        <span>
                          状态：
                          {({ idle: "空闲", running: "运行中", fault: "故障" } as Record<string, string>)[state.state] ||
                            state.state}
                        </span>
                        {state.alarm && <span style={{ color: "#8d3c2e" }}>报警：{state.alarm}</span>}
                        {portEntries.length > 0 && (
                          <p style={{ color: "var(--bp-muted, #677469)" }}>
                            端口：{portEntries.map(([p, v]) => `${p}=${JSON.stringify(v)}`).join(" · ")}
                          </p>
                        )}
                        {state.condition && (
                          <p>
                            {state.condition.kind === "guards"
                              ? "保护条件"
                              : state.condition.kind === "when"
                                ? "分支条件"
                                : "等待条件"}
                            （步骤 {state.condition.step}）　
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
                        <button type="button" onClick={() => onLocateStep(sid, state.step)}>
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
