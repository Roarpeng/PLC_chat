import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  Handle,
  MarkerType,
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  getSmoothStepPath,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeProps,
  type FinalConnectionState,
  type Node,
  type NodeProps,
  type OnConnectStartParams,
  type Rect,
  type ReactFlowInstance,
  getViewportForBounds,
  type Viewport,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { scanStationBlocked } from "../state/runtimeDebug";
import { stationLabel, stationLookup } from "./stationLabels";
import { groups, readable } from "./deviceModel";
import { computeStationFlowLayout } from "./cellWorkflowModel";
import type {
  BlueprintDiagnostic,
  BlueprintProject,
  BlueprintProposal,
  BlueprintStation,
  BlueprintView,
  CellReplay,
  ImportedObjectState,
  ReferenceEntry,
  StationLink,
  StationPort,
  StationStep,
} from "../state/stationWorkspace";

export interface BlueprintCanvasProps {
  project: BlueprintProject;
  baseProject?: BlueprintProject | null;
  view: BlueprintView;
  proposal?: BlueprintProposal | null;
  scan?: CellReplay["trace"][number] | null;
  replayMeta?: { scenarioName?: string; scanIndex?: number; live?: boolean } | null;
  objectStates?: ImportedObjectState[];
  diagnostics?: BlueprintDiagnostic[];
  onView: (view: BlueprintView | ((prev: BlueprintView) => BlueprintView)) => void;
  onEnter: (station: string) => void;
  onStep: (step: number) => void;
  /** 从总图直接进到某个工站的某一步（物理工位节点跳到控制它的步骤） */
  onOpenStep?: (station: string, step: number, location?: number) => void;
  onSelectStation?: (station: string, port?: string) => void;
  onSelectLink?: (linkId: string) => void;
  onTuneFlowNode?: (station: string, nodeId: string) => void;
  onInsertStepAfter?: (afterStep: number) => void;
  branchFilter?: number | null;
  onConnect: (connection: Connection) => void;
  onPropose?: (operation: Record<string, unknown>) => void;
  onLocate: (reference: string) => void;
  relayoutSignal?: number;
  /** 工具栏「适配视图」：每加一次就把当前这张图整体适配一遍。 */
  fitSignal?: number;
  /** 画布尺寸变了（编辑器打开 / 收起）：每加一次就立即校正一次视口，保证选中的步骤还在画面里。 */
  refitSignal?: number;
  /** 总览节点 IO 绑定进度 */
  stationIoStats?: Record<string, { bound: number; total: number }>;
  onGoBinding?: (stationId?: string) => void;
}

type DiffKind = "added" | "modified" | "removed";

type ScanStationState = CellReplay["trace"][number]["stations"][string];

type PortCategory = "command" | "feedback" | "data" | "interlock";

type StationNodeData = {
  station: BlueprintStation;
  selected: boolean;
  isNeighbor: boolean;
  isDimmed: boolean;
  selectedPort?: string;
  diff?: DiffKind;
  diffBadges?: string[];
  scanState?: ScanStationState;
  diagnostics: BlueprintDiagnostic[];
  compatibleHandles: Set<string> | null;
  connectingActive: boolean;
  ioStat?: { bound: number; total: number };
  onGoBinding?: (stationId?: string) => void;
  onSelect: (station: string, port?: string) => void;
  onEnter: (station: string) => void;
  onCollapseRegion?: (region: string) => void;
  onLocate: (reference: string) => void;
};

type RegionNodeData = {
  region: string;
  members: BlueprintStation[];
  selected: boolean;
  isNeighbor: boolean;
  isDimmed: boolean;
  diff?: DiffKind;
  diffCount: number;
  blockedAlerts: {
    station: string;
    step: number;
    expression: string;
    expected: boolean;
    observed: boolean | null;
    providers?: { reference: string; source: string; endpoint: string }[];
  }[];
  diagnostics: BlueprintDiagnostic[];
  onExpand: () => void;
  onLocate: (reference: string) => void;
};

type InterfaceNodeData = {
  number: string;
  title: string;
  signals: { name: string; dir: string; type: string; label: string; refCount: number }[];
  /** 控制这个物理工位的步骤：它名下的信号被步骤直接用到，或接在它的信号上的设备被步骤用到 */
  logic: InterfaceLogicStep[];
  highlighted: boolean;
  isDimmed: boolean;
  onLocate: (reference: string) => void;
  onOpenStep?: (station: string, step: number, location?: number) => void;
};

type HostNodeData = {
  ownerStation?: string;
  stepStation?: string;
  faultRule?: string;
  refs: { ref: string; count: number; label?: string }[];
  highlighted: boolean;
  isDimmed: boolean;
  onLocate: (reference: string) => void;
};

type ImportedNodeData = {
  item: ImportedObjectState;
};

type SubflowNodeData = {
  station: string;
  stationTitle: string;
  seqName: string;
  startStep: number;
  stepCount: number;
  callers: number[];
  hasReturn: boolean;
  active: boolean;
  blocked: boolean;
  diff?: DiffKind;
  onExpand: () => void;
};

type FlowGroupNodeData = {
  station: string;
  nodeId: string;
  badge: string;
  label: string;
  peerStation?: string;
  stepRange: [number, number];
  stepCount: number;
  detached?: boolean;
  active: boolean;
  blocked: boolean;
  diff?: DiffKind;
  onExpand: () => void;
  onTune?: () => void;
};

type StepNodeData = {
  station: string;
  step: StationStep;
  active: boolean;
  selected: boolean;
  diff?: DiffKind;
  diffNotes: string[];
  observed?: boolean | null;
  condition?: ScanStationState["condition"];
  blocked?: boolean;
  fault?: boolean;
  alarm?: string;
  refs: { ref: string; count: number }[];
  diagnostics: BlueprintDiagnostic[];
  connectingActive: boolean;
  compatibleIn: boolean;
  flowLocked?: boolean;
  flowManaged?: boolean;
  flowDetached?: boolean;
  onCollapseFlow?: () => void;
  onTuneFlow?: () => void;
  isEntry?: boolean;
  isDispatcher?: boolean;
  isFaultStep?: boolean;
  readableName?: string;
  readableWait?: string;
  readableDo?: string;
  readableThen?: string;
  readableWhenIfs?: string[];
  onInsertAfter?: () => void;
  onStep: (step: number) => void;
  onLocate: (reference: string) => void;
};

const COLORS = {
  sequence: "#355b43",
  branch: "#a36d31",
  call: "#594f9b",
  timeout: "#b24d38",
  data: "#568398",
  request: "#135c4b",
  ack: "#2d718d",
  interlock: "#9b5d1f",
  added: "#1f7a4c",
  modified: "#b87743",
  removed: "#b24d38",
};

const CATEGORY_LABELS: Record<PortCategory, string> = {
  command: "命令",
  feedback: "反馈",
  data: "数据",
  interlock: "联锁",
};

const ROLE_LABELS: Record<StationLink["role"], string> = {
  request: "请求",
  ack: "回执",
  data: "数据",
  interlock: "联锁",
};

function inferPortCategory(name: string, port: StationPort): PortCategory {
  if (port.category) return port.category;
  const lower = `${name} ${port.label || ""}`.toLowerCase();
  if (/interlock|permit|safe|enable|联锁|许可/.test(lower)) return "interlock";
  if (/ack|done|ready|complete|finish|回执|完成|就绪/.test(lower) && port.direction === "out") return "feedback";
  if (/cmd|req|start|run|trig|命令|请求|启动/.test(lower) && port.direction === "in") return "command";
  if (port.type !== "Bool") return "data";
  return port.direction === "out" ? "feedback" : "data";
}

function summarizeStatements(stmts: StationStep["do"]): string {
  return stmts
    .map(item => {
      if (item.call) return `${item.call}(${(item.args || []).join(",")})`;
      if (item.set) return `${item.set}=${String(item.value ?? "")}`;
      if (item.if) return `if ${item.if}`;
      return "";
    })
    .filter(Boolean)
    .join("、");
}

function extractStepRefs(step: StationStep): string[] {
  const chunks: string[] = [
    step.wait || "",
    step.stable || "",
    step.after || "",
    ...step.when.map(h => `${h.if} ${summarizeStatements(h.do || [])}`),
    summarizeStatements(step.do),
    summarizeStatements(step.then),
  ];
  const raw = chunks.join(" ").match(/\b(?:Port|IO|Host|Param)\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?/g) || [];
  return Array.from(new Set(raw));
}

function refCountInProject(project: BlueprintProject, ref: string): number {
  const direct = project.references?.[ref]?.uses.length;
  if (direct !== undefined) return direct;
  let count = 0;
  for (const st of project.stations) {
    for (const s of st.steps) {
      if (extractStepRefs(s).includes(ref)) count += 1;
    }
  }
  return count;
}

export interface InterfaceLogicStep {
  station: string;
  step: number;
  name: string;
}

/**
 * 一个物理工位（外部接口）由哪些步骤控制。物理工位自己没有步序，逻辑都在可执行工站的步骤里：
 * 它名下的信号被步骤直接用到的，以及接在它的信号上的设备（如 Dock[1..3]）被步骤用到的。
 */
export function interfaceLogicSteps(project: BlueprintProject, location: number): InterfaceLogicStep[] {
  const signals: BlueprintProject["signals"] = project.signals || {};
  const signalNames = Object.entries(signals)
    .filter(([, signal]) => signal.station === location)
    .map(([name]) => name);
  if (!signalNames.length) return [];
  // 设备接线里的信号名按完整标识符比较：EE_Clamp 不会算到 EE_Clamp2 头上
  const identifiers = (text: string): string[] => text.match(/[A-Za-z_]\w*/g) ?? [];
  const wiredDevices = new Set<string>();
  for (const station of project.stations) {
    const devices = (station as unknown as { devices?: Record<string, { io?: unknown }> }).devices ?? {};
    for (const [device, spec] of Object.entries(devices)) {
      const wired = identifiers(JSON.stringify(spec?.io ?? ""));
      if (signalNames.some((name) => wired.includes(name))) wiredDevices.add(`${station.station}.${device}`);
    }
  }
  const stepNames = new Map<string, string>();
  for (const station of project.stations) {
    for (const item of station.steps) stepNames.set(`${station.station}:${item.step}`, item.name);
  }
  const result: InterfaceLogicStep[] = [];
  const collect = (entry: ReferenceEntry) => {
    for (const item of entry.uses ?? []) {
      // 常驻监视（guards）和工站级配置没有步骤号，不算“控制它的步骤”
      if (typeof item.step !== "number") continue;
      const id = `${item.station}:${item.step}`;
      if (result.some((found) => found.station === item.station && found.step === item.step)) continue;
      result.push({ station: item.station, step: item.step, name: stepNames.get(id) || "" });
    }
  };
  for (const [ref, entry] of Object.entries(project.references || {})) {
    if (ref.startsWith("IO.") && signalNames.includes(ref.slice(3))) {
      collect(entry);
      continue;
    }
    const parts = ref.split(".");
    // 形如 ST60.Device.Dock.Open：设备接在这个工位的信号上才算
    if (parts[1] === "Device" && wiredDevices.has(`${parts[0]}.${parts[2]}`)) collect(entry);
  }
  return result.sort((a, b) => a.station.localeCompare(b.station) || a.step - b.step);
}

/** 步号列表压成一行：连续的步号合并成区间（200、201、202 → 200–202）。 */
export function compactStepNumbers(steps: number[]): string {
  const sorted = [...new Set(steps)].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let index = 0; index < sorted.length; index += 1) {
    let end = index;
    while (sorted[end + 1] === sorted[end] + 1) end += 1;
    parts.push(end - index >= 2 ? `${sorted[index]}–${sorted[end]}` : sorted.slice(index, end + 1).join("、"));
    index = end;
  }
  return parts.join("、");
}

/** 「由 ST60 的步骤 200、205–206 控制」；没有就是「还没有工站的步骤用到它的信号」。 */
export function interfaceLogicSummary(logic: InterfaceLogicStep[]): string {
  if (!logic.length) return "还没有工位的步骤用到它的信号";
  const owners = [...new Set(logic.map((item) => item.station))].join("、");
  return `由 ${owners} 的步骤 ${compactStepNumbers(logic.map((item) => item.step))} 控制`;
}

function diffStepFields(prev: StationStep, next: StationStep): string[] {
  const notes: string[] = [];
  if (prev.name !== next.name) notes.push(`名称: ${prev.name} → ${next.name}`);
  if (prev.stable_ms !== next.stable_ms) notes.push(`稳定时长: ${prev.stable_ms} ms → ${next.stable_ms} ms`);
  if ((prev.timeout_ms ?? null) !== (next.timeout_ms ?? null)) {
    notes.push(`超时: ${prev.timeout_ms ?? "无"} → ${next.timeout_ms ?? "无"} ms`);
  }
  if ((prev.wait || "") !== (next.wait || "")) notes.push(`检查条件: ${prev.wait || "无"} → ${next.wait || "无"}`);
  if ((prev.after || "") !== (next.after || "")) notes.push(`保持时长: ${prev.after || "无"} → ${next.after || "无"}`);
  if ((prev.next ?? null) !== (next.next ?? null)) notes.push(`顺序出口: ${prev.next ?? "无"} → ${next.next ?? "无"}`);
  if ((prev.call || "") !== (next.call || "")) notes.push(`调用: ${prev.call || "无"} → ${next.call || "无"}`);
  if (prev.return !== next.return) notes.push(`返回: ${prev.return ? "是" : "否"} → ${next.return ? "是" : "否"}`);
  if (JSON.stringify(prev.do) !== JSON.stringify(next.do)) notes.push("进入动作已修改");
  if (JSON.stringify(prev.then) !== JSON.stringify(next.then)) notes.push("满足后动作已修改");
  if (JSON.stringify(prev.when) !== JSON.stringify(next.when)) notes.push("优先分支已修改");
  return notes;
}

function findNonOverlappingPos(
  preferred: { x: number; y: number },
  occupied: { x: number; y: number; w: number; h: number }[],
  w = 270,
  h = 220,
): { x: number; y: number } {
  const collides = (x: number, y: number) =>
    occupied.some(box => x < box.x + box.w + 24 && x + w + 24 > box.x && y < box.y + box.h + 24 && y + h + 24 > box.y);
  if (!collides(preferred.x, preferred.y)) return preferred;
  for (let ring = 1; ring <= 10; ring += 1) {
    const candidates = [
      { x: preferred.x + ring * 310, y: preferred.y },
      { x: preferred.x, y: preferred.y + ring * 240 },
      { x: preferred.x + ring * 310, y: preferred.y + ring * 240 },
      { x: Math.max(40, preferred.x - ring * 310), y: preferred.y },
    ];
    for (const c of candidates) {
      if (!collides(c.x, c.y)) return c;
    }
  }
  return { x: preferred.x + 320, y: preferred.y + 240 };
}

/** 节点超过这个端口数就先折叠，免得调度节点被一长串端口撑高、盖住别的节点 */
const MAX_PORT_ROWS = 6;

/** 工站的身份：调度节点、普通工站，或者某个工位类型的第几个实例。 */
export function stationRoleLabel(
  station: Pick<BlueprintStation, "station" | "role" | "station_type" | "instances">,
): string {
  if (station.role === "process") return "调度节点";
  const group = station.instances ?? [];
  if (station.station_type && group.length > 1) {
    const index = group.findIndex((item) => item.station === station.station);
    return `实例 ${index + 1}/${group.length} · 类型 ${station.station_type}`;
  }
  return "执行工站";
}

/** 进入工站的悬停说明：调度节点只经端口协调；实例的步序和同类型实例共用。 */
export function stationEnterHint(
  station: Pick<BlueprintStation, "station" | "role" | "station_type" | "instances">,
): string {
  if (station.role === "process") return "调度节点：只发请求、等回执，不直接操作设备。点击进入它的步序";
  const group = (station.instances ?? []).filter((item) => item.station !== station.station);
  if (station.station_type && group.length > 0) {
    return `这份步序和同类型的 ${group.map(stationLabel).join("、")} 共用，改动会影响所有实例。点击进入`;
  }
  return "点击进入工站步序";
}

export function StationNode({ data }: NodeProps) {
  const {
    station,
    selected,
    isNeighbor,
    isDimmed,
    selectedPort,
    diff,
    diffBadges,
    scanState,
    diagnostics,
    compatibleHandles,
    connectingActive,
    ioStat,
    onGoBinding,
    onSelect,
    onEnter,
    onCollapseRegion,
    onLocate,
  } = data as unknown as StationNodeData;
  const [portsExpanded, setPortsExpanded] = useState(false);

  const entries = Object.entries(station.ports || {});
  const inPorts = entries.filter(([, p]) => p.direction === "in");
  const outPorts = entries.filter(([, p]) => p.direction === "out");
  // 折叠起来的端口行高为 0：行看不见，但端口点还在，连线照常画得出（汇到折叠处）
  const foldAfter = portsExpanded ? Number.POSITIVE_INFINITY : MAX_PORT_ROWS;
  const hiddenPorts =
    Math.max(0, inPorts.length - MAX_PORT_ROWS) + Math.max(0, outPorts.length - MAX_PORT_ROWS);
  const isFault = scanState?.state === "fault";
  const isBlocked = scanStationBlocked(scanState);
  const enterHint = stationEnterHint(station);

  const renderPortRow = ([name, port]: [string, StationPort], folded = false) => {
    const cat = inferPortCategory(name, port);
    const handleKey = `station:${station.station}:${name}`;
    const isCompat = compatibleHandles ? compatibleHandles.has(handleKey) : false;
    const isPortSelected = selected && selectedPort === name;
    return (
      <div
        key={name}
        role="button"
        tabIndex={folded ? -1 : 0}
        aria-hidden={folded || undefined}
        className={`bp-node__port${folded ? " bp-node__port--folded" : ""} bp-node__port--${port.direction}${isPortSelected ? " bp-node__port--selected" : ""}${connectingActive && isCompat ? " bp-node__port--compat" : ""}${connectingActive && !isCompat ? " bp-node__port--incompat" : ""}`}
        title={`${port.direction === "out" ? "输出" : "输入"} · ${CATEGORY_LABELS[cat]} · ${port.type}`}
        onClick={e => {
          e.stopPropagation();
          onSelect(station.station, name);
        }}
        onKeyDown={e => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            e.stopPropagation();
            onSelect(station.station, name);
          }
        }}
      >
        <Handle
          id={name}
          type={port.direction === "out" ? "source" : "target"}
          position={port.direction === "out" ? Position.Right : Position.Left}
          className={connectingActive && isCompat ? "bp-handle--compat" : undefined}
          style={{ top: "50%" }}
        />
        <div className="bp-port__meta">
          <span className={`bp-port__cat bp-port__cat--${cat}`}>{CATEGORY_LABELS[cat]}</span>
          <span className="bp-port__label">{port.label || name}</span>
        </div>
        <code>{name} · {port.type}</code>
      </div>
    );
  };

  return (
    <div
      className={[
        "bp-node bp-node--station",
        selected ? "bp-node--selected" : "",
        isNeighbor ? "bp-node--neighbor" : "",
        isDimmed ? "bp-node--dimmed" : "",
        isFault || isBlocked ? "bp-node--fault" : "",
        diff ? `bp-node--diff-${diff}` : "",
      ].filter(Boolean).join(" ")}
      onClick={e => {
        e.stopPropagation();
        onSelect(station.station);
      }}
      onDoubleClick={e => {
        e.stopPropagation();
        if (diff !== "removed") onEnter(station.station);
      }}
    >
      <Handle id="external-in" type="target" position={Position.Left} style={{ top: "24px" }} />
      <Handle id="external-out" type="source" position={Position.Right} style={{ top: "24px" }} />

      <div
        className="bp-node__header"
        title={diff === "removed" ? undefined : enterHint}
        onClick={e => {
          e.stopPropagation();
          if (diff !== "removed") onEnter(station.station);
        }}
      >
        <div className="bp-node__title-block">
          <small>
            {station.station} · {stationRoleLabel(station)}
            {station.region ? ` · ${station.region}` : ""}
          </small>
          <strong>{station.name}</strong>
        </div>
        <div className="bp-chip-row">
          {station.region && onCollapseRegion && (
            <button
              type="button"
              className="bp-chip-btn"
              style={{ fontSize: 11, padding: "2px 6px" }}
              title={`收起区域 ${station.region}`}
              onClick={e => {
                e.stopPropagation();
                onCollapseRegion(station.region!);
              }}
            >
              收起 {station.region}
            </button>
          )}
          {diff !== "removed" && (
            <button
              type="button"
              className="bp-node__enter-btn"
              title={enterHint}
              onClick={e => {
                e.stopPropagation();
                onEnter(station.station);
              }}
            >
              进入步序 →
            </button>
          )}
        </div>
      </div>

      {diff && (
        <div className={`bp-diff-badge bp-diff-badge--${diff}`}>
          {diff === "added" ? "＋ 新增工站" : diff === "removed" ? "－ 将删除" : "✎ 提案修改"}
          {diffBadges && diffBadges.length > 0 ? ` · ${diffBadges.join("；")}` : ""}
        </div>
      )}

      {(isFault || isBlocked) && scanState && (
        <div className="bp-node__alert">
          <strong>{isFault ? "⚠ 故障" : "⏸ 阻塞等待"} · 步 {scanState.step}</strong>
          {scanState.alarm && <span>{scanState.alarm}</span>}
          {scanState.condition && (
            <>
              <span>
                {scanState.condition.expression}（预期 {String(scanState.condition.expected)} / 观测{" "}
                {scanState.condition.observed === null ? "未知" : String(scanState.condition.observed)}）
              </span>
              {scanState.condition.providers?.length ? (
                <div className="bp-node__alert-links">
                  {scanState.condition.providers.map((p, idx) => (
                    <button
                      key={`${p.reference}:${idx}`}
                      type="button"
                      onClick={e => {
                        e.stopPropagation();
                        onLocate(p.reference);
                      }}
                    >
                      追查 {p.source} ({p.endpoint}) ↗
                    </button>
                  ))}
                </div>
              ) : null}
            </>
          )}
        </div>
      )}

      {diagnostics.length > 0 && (
        <div className="bp-node__diag">
          {diagnostics.map((d, i) => (
            <div key={i}>✕ {d.message}</div>
          ))}
        </div>
      )}

      {((station.flow_nodes || []).length > 0 || (ioStat && ioStat.total > 0)) && (
        <div className="bp-chip-row" style={{ marginBottom: 6 }}>
          {(() => {
            const fns = station.flow_nodes || [];
            const hasPick = fns.some((f) => f.template === "std.pick_pair" && !f.detached);
            const hasPlace = fns.some((f) => f.template === "std.place_pair" && !f.detached);
            const dualMerged = hasPick && hasPlace;
            const rendered: React.ReactNode[] = [];
            if (dualMerged) {
              const pickFn = fns.find((f) => f.template === "std.pick_pair");
              const placeFn = fns.find((f) => f.template === "std.place_pair");
              const needPair =
                (pickFn?.role === "standalone" || !pickFn?.peer_station) &&
                (placeFn?.role === "standalone" || !placeFn?.peer_station);
              rendered.push(
                <span
                  key="merged-pick-place"
                  className="ft-tpl-pill"
                  title={`取料 步 ${pickFn?.step_range.join("–")} + 放料 步 ${placeFn?.step_range.join("–")}`}
                >
                  标准取放 v1
                </span>,
              );
              if (needPair) {
                rendered.push(
                  <span key="need-pair" className="bp-badge bp-badge--pending" title="尚未绑定远端执行器/机器人">
                    待配对执行器
                  </span>,
                );
              }
            }
            fns.forEach((fn) => {
              if (dualMerged && (fn.template === "std.pick_pair" || fn.template === "std.place_pair") && !fn.detached) {
                return;
              }
              const shortBadge = fn.template.includes("general_work")
                ? `通用作业 v${fn.version}`
                : fn.template.includes("pick_place")
                  ? `标准取放 v${fn.version}`
                  : fn.template.includes("pick")
                    ? `STD-PICK v${fn.version}`
                    : fn.template.includes("place")
                      ? `STD-PLACE v${fn.version}`
                      : `${fn.template} v${fn.version}`;
              rendered.push(
                <span
                  key={fn.id}
                  className={`ft-tpl-pill${fn.detached ? " is-detached" : ""}`}
                  title={fn.label || shortBadge}
                >
                  {fn.detached ? `${shortBadge} · 已拆解` : shortBadge}
                </span>,
              );
            });
            if (ioStat && ioStat.total > 0) {
              const allBound = ioStat.bound >= ioStat.total;
              rendered.push(
                <button
                  key="io-progress"
                  type="button"
                  className={`bp-badge ${allBound ? "bp-badge--ready" : "bp-badge--pending"}`}
                  style={{ cursor: onGoBinding ? "pointer" : "default" }}
                  title={`物理 IO 绑定进度：${ioStat.bound}/${ioStat.total}，点击前往 ③ 绑定`}
                  onClick={(e) => {
                    if (!onGoBinding) return;
                    e.stopPropagation();
                    onGoBinding(station.station);
                  }}
                >
                  IO {ioStat.bound}/{ioStat.total}
                </button>,
              );
            }
            return rendered;
          })()}
        </div>
      )}

      {Object.keys(station.devices || {}).length > 0 && (
        <div className="bp-chip-row" style={{ marginBottom: 6 }}>
          {Object.entries(station.devices || {}).map(([devName, devInfo]) => {
            const devId = Array.isArray(devInfo.device_id) ? devInfo.device_id.join(",") : (devInfo.device_id || "");
            const loc = Array.isArray(devInfo.location) ? devInfo.location.join(",") : (devInfo.location || "");
            return (
              <span key={devName} className="bp-badge" title={`${devInfo.driver}${loc ? ` @ ${loc}` : ""}`}>
                {devId ? <code>{devId}</code> : null}
                {devId ? " · " : ""}
                {devInfo.label || devName}
                {loc ? ` @ ${loc}` : ""}
              </span>
            );
          })}
        </div>
      )}

      {entries.length > 0 ? (
        <div className="bp-node__ports">
          {inPorts.length > 0 && (
            <div className="bp-port-group">
              <div className="bp-port-group__title">输入端口 ({inPorts.length})</div>
              {inPorts.map((row, index) => renderPortRow(row, index >= foldAfter))}
            </div>
          )}
          {outPorts.length > 0 && (
            <div className="bp-port-group">
              <div className="bp-port-group__title">输出端口 ({outPorts.length})</div>
              {outPorts.map((row, index) => renderPortRow(row, index >= foldAfter))}
            </div>
          )}
          {hiddenPorts > 0 && (
            <button
              type="button"
              className="bp-node__ports-toggle"
              onClick={e => {
                e.stopPropagation();
                setPortsExpanded(value => !value);
              }}
            >
              {portsExpanded ? "收起端口" : `还有 ${hiddenPorts} 个端口，展开看`}
            </button>
          )}
        </div>
      ) : (
        <small className="bp-node__hint">点击标题或「进入步序」进入工站步序 · 点击端口选中</small>
      )}
    </div>
  );
}

function RegionNode({ data }: NodeProps) {
  const {
    region,
    members,
    selected,
    isNeighbor,
    isDimmed,
    diff,
    diffCount,
    blockedAlerts,
    diagnostics,
    onExpand,
    onLocate,
  } = data as unknown as RegionNodeData;

  const hasFault = blockedAlerts.length > 0 || diagnostics.length > 0;

  return (
    <div
      className={[
        "bp-node bp-node--region",
        selected ? "bp-node--selected" : "",
        isNeighbor ? "bp-node--neighbor" : "",
        isDimmed ? "bp-node--dimmed" : "",
        hasFault ? "bp-node--fault" : "",
        diff ? `bp-node--diff-${diff}` : "",
      ].filter(Boolean).join(" ")}
      onDoubleClick={e => {
        e.stopPropagation();
        onExpand();
      }}
    >
      <Handle id="external-in" type="target" position={Position.Left} style={{ top: "26px" }} />
      <Handle id="external-out" type="source" position={Position.Right} style={{ top: "26px" }} />
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>工艺区域（已折叠）</small>
          <strong>{region}</strong>
        </div>
        <button
          type="button"
          className="bp-node__enter-btn"
          onClick={e => {
            e.stopPropagation();
            onExpand();
          }}
        >
          展开区域
        </button>
      </div>
      <div className="bp-region__meta">
        <span>{members.length} 个执行工站</span>
        <span>{members.map(stationLabel).join(" · ")}</span>
      </div>
      {diffCount > 0 && (
        <div className={`bp-diff-badge bp-diff-badge--${diff || "modified"}`}>
          区域内含 {diffCount} 处提案变更
        </div>
      )}
      {blockedAlerts.length > 0 && (
        <div className="bp-node__alert">
          {blockedAlerts.map((alert, idx) => (
            <div key={`${alert.station}:${idx}`} className="bp-region__alert-item">
              <strong>⚠ {stationLookup(members)(alert.station)} 步 {alert.step} 阻塞</strong>
              <span>
                {alert.expression}（预期 {String(alert.expected)} / 观测{" "}
                {alert.observed === null ? "未知" : String(alert.observed)}）
              </span>
              {alert.providers?.map((p, pIdx) => (
                <button
                  key={`${p.reference}:${pIdx}`}
                  type="button"
                  onClick={e => {
                    e.stopPropagation();
                    onLocate(p.reference);
                  }}
                >
                  跳至提供端 {p.source} ({p.endpoint}) ↗
                </button>
              ))}
            </div>
          ))}
        </div>
      )}
      {diagnostics.length > 0 && (
        <div className="bp-node__diag">
          {diagnostics.map((d, i) => (
            <div key={i}>✕ {d.station ? `${d.station}: ` : ""}{d.message}</div>
          ))}
        </div>
      )}
    </div>
  );
}

/** 物理工位 / 外部接口节点：自己没有步序，只说明气缸和传感器装在哪里；写明由哪些步骤控制，双击直接进去。 */
export function InterfaceNode({ data }: NodeProps) {
  const { number, title, signals, logic, highlighted, isDimmed, onLocate, onOpenStep } =
    data as unknown as InterfaceNodeData;
  const steps = logic ?? [];
  const summary = interfaceLogicSummary(steps);
  return (
    <div
      className={[
        "bp-node bp-node--interface",
        highlighted ? "bp-node--neighbor" : "",
        isDimmed ? "bp-node--dimmed" : "",
      ].filter(Boolean).join(" ")}
      title={
        steps.length
          ? `物理工位，没有自己的步序：${summary}。双击进入控制它的步骤，单击查看它的信号`
          : "外部接口 / 物理工位，没有独立步序；单击查看信号，物理地址在第 ③ 步绑定"
      }
      onClick={e => {
        e.stopPropagation();
        onLocate(`Interface.${number}`);
      }}
      onDoubleClick={e => {
        e.stopPropagation();
        if (steps.length && onOpenStep) onOpenStep(steps[0].station, steps[0].step, Number(number));
        else onLocate(`Interface:${number}`);
      }}
    >
      <Handle id="target" type="target" position={Position.Left} style={{ top: "24px" }} />
      <Handle id="source" type="source" position={Position.Right} style={{ top: "24px" }} />
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>物理工位 · 位置 {number}</small>
          <strong>{title}</strong>
        </div>
        <span className="bp-badge bp-badge--pending">IO 待绑定</span>
      </div>
      <div className="bp-interface__signals">
        {signals.slice(0, 6).map(sig => (
          <button
            key={sig.name}
            type="button"
            className="bp-interface__signal"
            onClick={e => {
              e.stopPropagation();
              onLocate(`IO.${sig.name}`);
            }}
          >
            <span>{sig.dir} · {sig.label || sig.name}</span>
            <code>{sig.type}{sig.refCount ? ` · 引用 ${sig.refCount}` : ""}</code>
          </button>
        ))}
        {signals.length > 6 && <small className="bp-node__hint">还有 {signals.length - 6} 个信号…</small>}
      </div>
      <small className="bp-node__hint bp-node__hint--logic">{summary}</small>
      <small className="bp-node__hint">
        {steps.length ? "没有自己的步序 · 双击进入控制它的步骤" : "没有自己的步序 · 点信号去绑定物理地址"}
      </small>
    </div>
  );
}

function HostNode({ data }: NodeProps) {
  const { ownerStation, stepStation, faultRule, refs, highlighted, isDimmed, onLocate } = data as unknown as HostNodeData;
  return (
    <div
      className={[
        "bp-node bp-node--host",
        highlighted ? "bp-node--neighbor" : "",
        isDimmed ? "bp-node--dimmed" : "",
      ].filter(Boolean).join(" ")}
      title="上位机接口（无独立步序），双击查看状态汇总与引用"
      onClick={e => {
        e.stopPropagation();
        onLocate("Host.main");
      }}
      onDoubleClick={e => {
        e.stopPropagation();
        onLocate("Host:main");
      }}
    >
      <Handle id="target" type="target" position={Position.Left} style={{ top: "26px" }} />
      <Handle id="source" type="source" position={Position.Right} style={{ top: "26px" }} />
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>上位机接口 · HOST</small>
          <strong>整线主控与状态汇总</strong>
        </div>
        <span className="bp-badge bp-badge--host">Host</span>
      </div>
      <div className="bp-host__meta">
        {ownerStation && <div>状态写入归属：<code>{ownerStation}</code></div>}
        {stepStation && <div>主步序来源：<code>{stepStation}</code></div>}
        {faultRule && <div>故障汇总规则：<code>{faultRule}</code></div>}
      </div>
      {refs.length > 0 && (
        <div className="bp-node__refs">
          {refs.map(item => (
            <button
              key={item.ref}
              type="button"
              onClick={e => {
                e.stopPropagation();
                onLocate(item.ref);
              }}
            >
              {item.ref} ({item.count}) ↗
            </button>
          ))}
        </div>
      )}
      <small className="bp-node__hint">上位机接口（无独立步序）· 点击引用跳至步序</small>
    </div>
  );
}

function ImportedNode({ data }: NodeProps) {
  const { item } = data as unknown as ImportedNodeData;
  return (
    <div className="bp-node bp-node--imported" aria-disabled="true">
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>{item.kind || "TIA 对象"} · 导入识别</small>
          <strong>{item.name}</strong>
        </div>
        <span className="bp-badge bp-badge--readonly">待确认 · 不可编译编辑</span>
      </div>
      {item.reason && <p className="bp-imported__reason">{item.reason}</p>}
    </div>
  );
}

function SubflowNode({ data }: NodeProps) {
  const { stationTitle, seqName, startStep, stepCount, callers, hasReturn, active, blocked, diff, onExpand } =
    data as unknown as SubflowNodeData;
  return (
    <div
      className={[
        "bp-node bp-node--subflow",
        active ? "bp-node--active" : "",
        blocked ? "bp-node--fault" : "",
        diff ? `bp-node--diff-${diff}` : "",
      ].filter(Boolean).join(" ")}
      onDoubleClick={e => {
        e.stopPropagation();
        onExpand();
      }}
    >
      <Handle id="in" type="target" position={Position.Top} />
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>{stationTitle} · 子流程（已折叠）</small>
          <strong>{seqName}</strong>
        </div>
        <button
          type="button"
          className="bp-node__enter-btn"
          onClick={e => {
            e.stopPropagation();
            onExpand();
          }}
        >
          展开子流程
        </button>
      </div>
      <div className="bp-subflow__markers">
        <span className="bp-badge">入口: 步 {startStep}</span>
        <span className="bp-badge">含 {stepCount} 步</span>
        {callers.length > 0 && <span className="bp-badge">调用自: {callers.join(", ")}</span>}
        {hasReturn && <span className="bp-badge bp-badge--call">返回调用处</span>}
      </div>
      {blocked && <div className="bp-node__alert">⚠ 子流程内含阻塞或故障步，展开查看详情</div>}
      <Handle id="next" type="source" position={Position.Bottom} />
      <Handle id="branch" type="source" position={Position.Right} style={{ top: "55%" }} />
    </div>
  );
}

function FlowGroupNode({ data }: NodeProps) {
  const {
    badge,
    label,
    peerStation,
    stepRange,
    stepCount,
    detached,
    active,
    blocked,
    diff,
    onExpand,
    onTune,
  } = data as unknown as FlowGroupNodeData;
  return (
    <div
      className={[
        "bp-node bp-node--subflow ft-group-node",
        active ? "bp-node--active" : "",
        blocked ? "bp-node--fault" : "",
        diff ? `bp-node--diff-${diff}` : "",
      ].filter(Boolean).join(" ")}
      onDoubleClick={(e) => {
        e.stopPropagation();
        onExpand();
      }}
    >
      <Handle id="in" type="target" position={Position.Top} />
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>
            {badge} · 复合流程节点
            {peerStation ? ` · 对接 ${peerStation}` : ""}
          </small>
          <strong>{label}</strong>
        </div>
        <div className="bp-chip-row">
          {onTune && (
            <button
              type="button"
              className="bp-node__enter-btn"
              onClick={(e) => {
                e.stopPropagation();
                onTune();
              }}
            >
              微调
            </button>
          )}
          <button
            type="button"
            className="bp-node__enter-btn"
            onClick={(e) => {
              e.stopPropagation();
              onExpand();
            }}
          >
            展开 {stepCount} 步
          </button>
        </div>
      </div>
      <div className="bp-subflow__markers">
        <span className="bp-badge">步序 {stepRange[0]}–{stepRange[1]}</span>
        <span className="bp-badge">{detached ? "已拆解" : "🔒 安全骨架保护"}</span>
      </div>
      {blocked && <div className="bp-node__alert">⚠ 流程内含阻塞或故障步，展开查看详情</div>}
      <Handle id="next" type="source" position={Position.Bottom} />
      <Handle id="branch" type="source" position={Position.Right} style={{ top: "55%" }} />
    </div>
  );
}

function StepNode({ data }: NodeProps) {
  const {
    step,
    active,
    selected,
    diff,
    diffNotes,
    observed,
    condition,
    blocked,
    fault,
    alarm,
    refs,
    diagnostics,
    connectingActive,
    compatibleIn,
    flowLocked,
    flowManaged,
    flowDetached,
    onCollapseFlow,
    onTuneFlow,
    isEntry,
    isDispatcher,
    isFaultStep,
    readableName,
    readableWait,
    readableDo,
    readableThen,
    readableWhenIfs,
    onInsertAfter,
    onStep,
    onLocate,
  } = data as unknown as StepNodeData;

  const rawDo = summarizeStatements(step.do);
  const rawThen = summarizeStatements(step.then);
  const doSummary = readableDo || rawDo;
  const thenSummary = readableThen || rawThen;
  const isBlocked = active && (blocked ?? (observed === false || observed === null));
  const isFault = active && fault === true;

  return (
    <div
      className={[
        "bp-node bp-node--step",
        isEntry ? "bp-node--step-entry" : "",
        isDispatcher ? "bp-node--step-dispatcher" : "",
        isFaultStep ? "bp-node--step-fault" : "",
        active ? "bp-node--active" : "",
        selected ? "bp-node--selected" : "",
        isBlocked || isFault ? "bp-node--fault" : "",
        diff ? `bp-node--diff-${diff}` : "",
      ].filter(Boolean).join(" ")}
      onClick={e => {
        e.stopPropagation();
        onStep(step.step);
      }}
      onDoubleClick={e => {
        e.stopPropagation();
        onStep(step.step);
      }}
    >
      <Handle
        id="in"
        type="target"
        position={Position.Top}
        className={connectingActive && compatibleIn ? "bp-handle--compat" : undefined}
      />

      <div className="bp-node__title">
        <div className="bp-step__top">
          <small>STEP {step.step}</small>
          <div className="bp-step__badges">
            {isEntry && <span className="bp-badge bp-badge--ready">入口</span>}
            {isDispatcher && !isEntry && <span className="bp-badge bp-badge--pending">条件分流</span>}
            {isFaultStep && <span className="bp-badge bp-badge--timeout">异常出口</span>}
            {step.call && <span className="bp-badge bp-badge--call">调用 {step.call}</span>}
            {step.return && <span className="bp-badge bp-badge--return">返回</span>}
            {step.timeout_ms != null && (
              <span className="bp-badge bp-badge--timeout">
                超时 {step.timeout_ms} ms{step.on_timeout?.goto != null ? ` → 第 ${step.on_timeout.goto} 步` : step.on_timeout?.alarm ? ` → 报警 · ${step.on_timeout.alarm.problem}` : ""}
              </span>
            )}
            {step.no_guard && <span className="bp-badge">no_guard</span>}
            {flowManaged && !flowDetached && (
              <span className={`ft-lock-tag${flowLocked ? " is-locked" : ""}`}>
                {flowLocked ? "🔒 安全骨架" : "🔧 可微调槽"}
              </span>
            )}
            {flowManaged && flowDetached && <span className="ft-lock-tag is-detached">已拆解</span>}
            {onCollapseFlow && (
              <button
                type="button"
                className="bp-chip-btn"
                style={{ padding: "1px 6px", fontSize: 11 }}
                onClick={(e) => {
                  e.stopPropagation();
                  onCollapseFlow();
                }}
              >
                收起流程块
              </button>
            )}
            {onTuneFlow && !onCollapseFlow && (
              <button
                type="button"
                className="bp-chip-btn"
                style={{ padding: "1px 6px", fontSize: 11 }}
                onClick={(e) => {
                  e.stopPropagation();
                  onTuneFlow();
                }}
              >
                微调
              </button>
            )}
          </div>
        </div>
        <strong>{readableName || step.name}</strong>
      </div>

      {isFault && alarm && (
        <div className="bp-node__alert">
          <strong>⚠ 故障</strong>
          <span>{alarm}</span>
        </div>
      )}

      {diff && (
        <div className={`bp-diff-badge bp-diff-badge--${diff}`}>
          {diff === "added" ? "＋ 新增步骤" : diff === "removed" ? "－ 将删除" : "✎ 提案修改"}
          {diffNotes.map((note, idx) => (
            <div key={idx} className="bp-diff-badge__line">{note}</div>
          ))}
        </div>
      )}

      {doSummary && (
        <p title={rawDo && doSummary !== rawDo ? `原始：${rawDo}` : undefined}>
          <b>进入时执行</b> {doSummary}
        </p>
      )}

      {(step.wait || step.after || step.stable_ms > 0) && (
        <p
          className={isBlocked ? "bp-node__blocked" : ""}
          title={step.wait && readableWait && readableWait !== step.wait ? `原始条件：${step.wait}` : undefined}
        >
          <b>每扫检查</b> {readableWait || step.wait || "保持计时"}
          {step.after ? ` · 持续 ${step.after}` : ""}
          {step.stable_ms > 0 ? ` · 连续 ${step.stable_ms} ms` : ""}
          {active && observed === null ? " · 观测：未知" : ""}
          {active && observed === false ? " · 观测：false（未满足）" : ""}
          {active && observed === true ? " · 观测：true" : ""}
        </p>
      )}

      {active && condition && (
        <div className="bp-node__condition">
          <span>
            预期 <code>{String(condition.expected)}</code> · 观测{" "}
            <code>{condition.observed === null ? "未知" : String(condition.observed)}</code>
          </span>
          {condition.providers?.length ? (
            <div className="bp-node__alert-links">
              {condition.providers.map((p, idx) => (
                <button
                  key={`${p.reference}:${idx}`}
                  type="button"
                  onClick={e => {
                    e.stopPropagation();
                    onLocate(p.reference);
                  }}
                >
                  {p.endpoint} ← {p.source} ↗
                </button>
              ))}
            </div>
          ) : null}
        </div>
      )}

      {step.when.length > 0 && (
        <div className="bp-step__when">
          <b>优先分支 ({step.when.length})</b>
          {step.when.map((handler, idx) => (
            <div
              key={idx}
              className="bp-step__when-item"
              title={
                readableWhenIfs?.[idx] && readableWhenIfs[idx] !== handler.if
                  ? `原始条件：${handler.if}`
                  : undefined
              }
            >
              <span>{idx + 1} · {readableWhenIfs?.[idx] || handler.if}</span>
              <code>
                {handler.goto != null
                  ? `→ 步 ${handler.goto}`
                  : handler.call
                    ? `→ 调用 ${handler.call}`
                    : handler.return != null
                      ? `→ 返回 ${handler.return}`
                      : handler.alarm
                        ? `→ 报警 ${handler.alarm.problem}`
                        : "→ 动作"}
              </code>
            </div>
          ))}
        </div>
      )}

      {thenSummary && (
        <p title={rawThen && thenSummary !== rawThen ? `原始：${rawThen}` : undefined}>
          <b>满足后执行</b> {thenSummary}
        </p>
      )}

      {diagnostics.length > 0 && (
        <div className="bp-node__diag">
          {diagnostics.map((d, i) => (
            <div key={i}>✕ {d.message}</div>
          ))}
        </div>
      )}

      {refs.length > 0 && (
        <div className="bp-node__refs">
          {refs.map(item => (
            <button
              key={item.ref}
              type="button"
              onClick={e => {
                e.stopPropagation();
                onLocate(item.ref);
              }}
            >
              {item.ref}{item.count > 1 ? ` (${item.count})` : ""} ↗
            </button>
          ))}
        </div>
      )}

      {selected && onInsertAfter && step.next != null && (
        <div className="bp-node__refs" style={{ justifyContent: "flex-end", marginTop: 4 }}>
          <button
            type="button"
            className="bp-chip-btn"
            style={{ fontSize: 11, padding: "2px 8px" }}
            onClick={(e) => {
              e.stopPropagation();
              onInsertAfter();
            }}
          >
            + 后插步
          </button>
        </div>
      )}

      <Handle id="next" type="source" position={Position.Bottom} />
      <Handle id="branch" type="source" position={Position.Right} style={{ top: "48%" }} />
      <Handle id="call" type="source" position={Position.Right} style={{ top: "75%" }} />
      <Handle id="timeout" type="source" position={Position.Left} style={{ top: "75%" }} />
    </div>
  );
}

function FlowInsertEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  markerEnd,
  style,
  label,
  labelStyle,
  data,
}: EdgeProps) {
  const [edgePath, labelX, labelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 10,
  });
  const edgeData = data as { afterStep?: number; onInsertAfter?: (afterStep: number) => void } | undefined;

  return (
    <>
      <BaseEdge id={id} path={edgePath} markerEnd={markerEnd} style={style} />
      <EdgeLabelRenderer>
        <div
          className="nopan nodrag"
          style={{
            position: "absolute",
            transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            gap: 3,
            pointerEvents: "all",
          }}
        >
          {label && (
            <span
              style={{
                background: "rgba(255,255,255,0.92)",
                border: "1px solid #cbd2dc",
                borderRadius: 4,
                padding: "1px 6px",
                fontSize: 10,
                color: (labelStyle?.fill as string) || "#1d4ed8",
                whiteSpace: "nowrap",
              }}
            >
              {String(label)}
            </span>
          )}
          {edgeData?.afterStep != null && edgeData?.onInsertAfter && (
            <button
              type="button"
              className="wf-edge-plus"
              style={{ width: 18, height: 18, fontSize: 12 }}
              title={`在步 ${edgeData.afterStep} 后插入新步骤`}
              aria-label={`在步 ${edgeData.afterStep} 后插入新步骤`}
              onClick={(e) => {
                e.stopPropagation();
                edgeData.onInsertAfter?.(edgeData.afterStep!);
              }}
            >
              +
            </button>
          )}
        </div>
      </EdgeLabelRenderer>
    </>
  );
}

const nodeTypes = {
  station: StationNode,
  region: RegionNode,
  interface: InterfaceNode,
  host: HostNode,
  imported: ImportedNode,
  subflow: SubflowNode,
  flowGroup: FlowGroupNode,
  step: StepNode,
};

const edgeTypes = {
  flowInsert: FlowInsertEdge,
};

function computeProjectGraph(
  props: BlueprintCanvasProps,
  selectedStation: string | undefined,
  selectedPort: string | undefined,
  compatibleHandles: Set<string> | null,
  connectingActive: boolean,
  onSelectStationInternal: (station: string, port?: string) => void,
  onSelectLinkInternal: (linkId: string) => void,
  showHostEdges = false,
): { nodes: Node[]; edges: Edge[]; expandedRelations: string[] } {
  const { project, baseProject, view, proposal, scan, objectStates, diagnostics = [] } = props;
  const collapsed = new Set(view.collapsed || []);
  const expandedRelations = view.expanded_relations || [];
  const expandedSet = new Set(expandedRelations);

  const addedStations = new Set(proposal?.graph_diff?.added_stations || []);
  const modifiedStations = new Set(proposal?.graph_diff?.modified_stations || []);
  const removedStations = new Set(proposal?.graph_diff?.removed_stations || []);
  for (const nid of proposal?.graph_diff?.added_nodes || []) addedStations.add(nid.replace(/^station:/, ""));
  for (const nid of proposal?.graph_diff?.modified_nodes || []) modifiedStations.add(nid.replace(/^station:/, ""));
  for (const nid of proposal?.graph_diff?.removed_nodes || []) removedStations.add(nid.replace(/^station:/, ""));
  const addedLinks = new Set(proposal?.graph_diff?.added_links || []);
  const modifiedLinks = new Set(proposal?.graph_diff?.modified_links || []);
  const removedLinks = new Set(proposal?.graph_diff?.removed_links || []);

  if (proposal && baseProject) {
    const baseById = new Map(baseProject.stations.map(s => [s.station, s]));
    const currById = new Map(project.stations.map(s => [s.station, s]));
    for (const s of project.stations) {
      const prev = baseById.get(s.station);
      if (!prev) addedStations.add(s.station);
      else if (JSON.stringify(prev) !== JSON.stringify(s)) modifiedStations.add(s.station);
    }
    for (const prev of baseProject.stations) {
      if (!currById.has(prev.station)) removedStations.add(prev.station);
    }
    const baseLinks = baseProject.links || {};
    const currLinks = project.links || {};
    for (const [id, link] of Object.entries(currLinks)) {
      if (!baseLinks[id]) addedLinks.add(id);
      else if (JSON.stringify(baseLinks[id]) !== JSON.stringify(link)) modifiedLinks.add(id);
    }
    for (const id of Object.keys(baseLinks)) {
      if (!currLinks[id]) removedLinks.add(id);
    }
  } else if (proposal?.operation) {
    if (typeof proposal.operation.station === "string") modifiedStations.add(proposal.operation.station);
    if (proposal.operation.kind === "link" && typeof proposal.operation.id === "string") {
      modifiedLinks.add(proposal.operation.id);
    }
  }

  const regionMembers = new Map<string, BlueprintStation[]>();
  for (const station of project.stations) {
    if (station.region) {
      regionMembers.set(station.region, [...(regionMembers.get(station.region) || []), station]);
    }
  }

  const idOf = (station: BlueprintStation) =>
    station.region && collapsed.has(station.region) ? `region:${station.region}` : `station:${station.station}`;

  const stationByName = new Map(project.stations.map(s => [s.station, s]));
  const baseStationByName = new Map((baseProject?.stations || []).map(s => [s.station, s]));

  // Direct neighbor computation for G-02 highlighting
  const neighborNodeIds = new Set<string>();
  const highlightedLinkIds = new Set<string>();
  if (selectedStation) {
    const selSt = stationByName.get(selectedStation);
    if (selSt) neighborNodeIds.add(idOf(selSt));
    for (const [linkId, link] of Object.entries(project.links || {})) {
      const srcName = link.source.split(".")[0];
      const tgtName = link.target.split(".")[0];
      const srcPort = link.source.split(".")[1];
      const tgtPort = link.target.split(".")[1];
      const portMatch = !selectedPort ||
        (srcName === selectedStation && srcPort === selectedPort) ||
        (tgtName === selectedStation && tgtPort === selectedPort);
      if ((srcName === selectedStation || tgtName === selectedStation) && portMatch) {
        highlightedLinkIds.add(linkId);
        const sObj = stationByName.get(srcName);
        const tObj = stationByName.get(tgtName);
        if (sObj) neighborNodeIds.add(idOf(sObj));
        if (tObj) neighborNodeIds.add(idOf(tObj));
      }
    }
    for (const [ref, entry] of Object.entries(project.references || {})) {
      if (!entry.uses.some(u => u.station === selectedStation)) continue;
      if (ref.startsWith("IO.")) {
        const sig = project.signals[ref.slice(3)];
        if (sig?.station !== undefined) neighborNodeIds.add(`interface:${sig.station}`);
      } else if (ref.startsWith("Host.")) {
        neighborNodeIds.add("host:main");
      }
    }
  }

  const hasSelection = Boolean(selectedStation);
  const occupied: { x: number; y: number; w: number; h: number }[] = [];
  const registerBox = (pos: { x: number; y: number }, w = 270, h = 220) => {
    occupied.push({ x: pos.x, y: pos.y, w, h });
    return pos;
  };
  for (const [key, pos] of Object.entries(view.positions || {})) {
    if (!key.includes(":") || key.startsWith("station:") || key.startsWith("region:") || key.startsWith("interface:") || key.startsWith("host:") || key.startsWith("imported:")) {
      occupied.push({ x: pos.x, y: pos.y, w: 270, h: 220 });
    }
  }

  const nodes: Node[] = [];

  // 1. RegionNodes (collapsed regions)
  let regionIdx = 0;
  for (const [region, members] of regionMembers) {
    if (!collapsed.has(region)) continue;
    const id = `region:${region}`;
    const blockedAlerts: RegionNodeData["blockedAlerts"] = [];
    let diffCount = 0;
    let regionDiff: DiffKind | undefined;
    for (const m of members) {
      if (addedStations.has(m.station) || modifiedStations.has(m.station)) {
        diffCount += 1;
        regionDiff = addedStations.has(m.station) ? "added" : "modified";
      }
      const stScan = scan?.stations[m.station];
      if (stScan && (stScan.state === "fault" || scanStationBlocked(stScan))) {
        blockedAlerts.push({
          station: m.station,
          step: stScan.step,
          expression: stScan.condition?.expression || (stScan.alarm ? `报警: ${stScan.alarm}` : "状态故障"),
          expected: stScan.condition?.expected ?? true,
          observed: stScan.condition?.observed ?? null,
          providers: stScan.condition?.providers,
        });
      }
    }
    const regionDiags = diagnostics.filter(d => members.some(m => m.station === d.station));
    const preferred = { x: 80 + (regionIdx % 3) * 340, y: 60 + Math.floor(regionIdx / 3) * 240 };
    const pos = view.positions?.[id] || registerBox(findNonOverlappingPos(preferred, occupied));
    regionIdx += 1;
    nodes.push({
      id,
      type: "region",
      position: pos,
      data: {
        region,
        members,
        selected: members.some(m => m.station === selectedStation),
        isNeighbor: neighborNodeIds.has(id),
        isDimmed: hasSelection && !neighborNodeIds.has(id),
        diff: regionDiff,
        diffCount,
        blockedAlerts,
        diagnostics: regionDiags,
        onExpand: () => props.onView((prev) => ({ ...prev, collapsed: (prev.collapsed || []).filter(item => item !== region) })),
        onLocate: props.onLocate,
      } satisfies RegionNodeData,
    });
  }

  // 2. StationNodes (uncollapsed executable stations + removed ghost stations)
  const renderStations: { station: BlueprintStation; diff?: DiffKind }[] = [];
  for (const s of project.stations) {
    if (s.region && collapsed.has(s.region)) continue;
    const diff: DiffKind | undefined = addedStations.has(s.station)
      ? "added"
      : modifiedStations.has(s.station)
        ? "modified"
        : undefined;
    renderStations.push({ station: s, diff });
  }
  for (const removedName of removedStations) {
    const ghost = baseStationByName.get(removedName);
    if (!ghost) continue;
    if (ghost.region && collapsed.has(ghost.region)) continue;
    renderStations.push({ station: ghost, diff: "removed" });
  }

  renderStations.forEach(({ station, diff }, index) => {
    const id = `station:${station.station}`;
    const preferred = { x: 110 + (index % 4) * 340, y: 60 + Math.floor(index / 4) * 290 };
    const pos = view.positions?.[id] || registerBox(findNonOverlappingPos(preferred, occupied));
    const stDiags = diagnostics.filter(d => d.station === station.station);
    const diffBadges: string[] = [];
    if (diff === "modified" && baseStationByName.has(station.station)) {
      const prev = baseStationByName.get(station.station)!;
      if (prev.steps.length !== station.steps.length) {
        diffBadges.push(`步数 ${prev.steps.length} → ${station.steps.length}`);
      }
      const prevPorts = Object.keys(prev.ports || {}).length;
      const currPorts = Object.keys(station.ports || {}).length;
      if (prevPorts !== currPorts) diffBadges.push(`端口 ${prevPorts} → ${currPorts}`);
    }
    nodes.push({
      id,
      type: "station",
      position: pos,
      data: {
        station,
        selected: selectedStation === station.station,
        isNeighbor: neighborNodeIds.has(id) && selectedStation !== station.station,
        isDimmed: hasSelection && !neighborNodeIds.has(id),
        selectedPort: selectedStation === station.station ? selectedPort : undefined,
        diff,
        diffBadges,
        scanState: scan?.stations[station.station],
        diagnostics: stDiags,
        compatibleHandles,
        connectingActive,
        ioStat: props.stationIoStats?.[station.station],
        onGoBinding: props.onGoBinding,
        onSelect: onSelectStationInternal,
        onEnter: props.onEnter,
        onCollapseRegion: (region) =>
          props.onView((prev) => ({
            ...prev,
            collapsed: Array.from(new Set([...(prev.collapsed || []), region])),
          })),
        onLocate: props.onLocate,
      } satisfies StationNodeData,
    });
  });

  // 3. InterfaceNodes (external locations + signals)
  const activeNumbers = new Set(project.stations.map(item => item.number));
  let ifaceIdx = 0;
  for (const [number, title] of Object.entries(project.locations || {})) {
    if (activeNumbers.has(Number(number))) continue;
    const signals = Object.entries(project.signals || {})
      .filter(([, signal]) => signal.station === Number(number))
      .map(([name, signal]) => ({
        name,
        dir: signal.dir,
        type: signal.type,
        label: signal.label,
        refCount: refCountInProject(project, `IO.${name}`),
      }));
    if (!signals.length) continue;
    const id = `interface:${number}`;
    const preferred = { x: 80 + (ifaceIdx % 4) * 340, y: 540 + Math.floor(ifaceIdx / 4) * 200 };
    const pos = view.positions?.[id] || registerBox(findNonOverlappingPos(preferred, occupied, 250, 180));
    ifaceIdx += 1;
    nodes.push({
      id,
      type: "interface",
      position: pos,
      data: {
        number,
        title,
        signals,
        logic: interfaceLogicSteps(project, Number(number)),
        highlighted: neighborNodeIds.has(id),
        isDimmed: hasSelection && !neighborNodeIds.has(id),
        onLocate: props.onLocate,
        onOpenStep: props.onOpenStep,
      } satisfies InterfaceNodeData,
    });
  }

  // 4. HostNode (from project.host or Host.* references)
  const hostRefs = Object.entries(project.references || {})
    .filter(([ref]) => ref.startsWith("Host."))
    .map(([ref, entry]) => ({ ref, count: entry.uses.length }));
  if (project.host || hostRefs.length > 0) {
    const id = "host:main";
    const preferred = { x: 80, y: 540 + Math.ceil(Math.max(1, ifaceIdx) / 4) * 200 };
    const pos = view.positions?.[id] || registerBox(findNonOverlappingPos(preferred, occupied, 260, 170));
    nodes.push({
      id,
      type: "host",
      position: pos,
      data: {
        ownerStation: project.host?.owner_station,
        stepStation: project.host?.step_station,
        faultRule: project.host?.fault_rule,
        refs: hostRefs,
        highlighted: neighborNodeIds.has(id),
        isDimmed: hasSelection && !neighborNodeIds.has(id),
        onLocate: props.onLocate,
      } satisfies HostNodeData,
    });
  }

  // 5. ImportedNodes (unrestored imported TIA objects)
  const unrestored = (objectStates || []).filter(
    item => item.restored === false || item.executable === false || item.state === "pending_confirmation",
  );
  unrestored.forEach((item, idx) => {
    const id = `imported:${item.id || item.name}`;
    const preferred = { x: 420 + (idx % 3) * 300, y: 540 + Math.floor(idx / 3) * 160 };
    const pos = view.positions?.[id] || registerBox(findNonOverlappingPos(preferred, occupied, 240, 130));
    nodes.push({
      id,
      type: "imported",
      position: pos,
      data: { item } satisfies ImportedNodeData,
    });
  });

  // 6. Business Relation Bundling & Expanded Links
  const edges: Edge[] = [];
  const allLinkEntries: { id: string; link: StationLink; diff?: DiffKind }[] = [];
  for (const [id, link] of Object.entries(project.links || {})) {
    const diff: DiffKind | undefined = addedLinks.has(id)
      ? "added"
      : modifiedLinks.has(id)
        ? "modified"
        : undefined;
    allLinkEntries.push({ id, link, diff });
  }
  if (baseProject?.links) {
    for (const id of removedLinks) {
      const removed = baseProject.links[id];
      if (removed) allLinkEntries.push({ id, link: removed, diff: "removed" });
    }
  }

  const bundles = new Map<string, { relation: string; source: string; target: string; items: typeof allLinkEntries }>();

  for (const entry of allLinkEntries) {
    const { id, link, diff } = entry;
    const srcStationName = link.source.split(".")[0];
    const tgtStationName = link.target.split(".")[0];
    const srcPort = link.source.split(".")[1];
    const tgtPort = link.target.split(".")[1];
    const srcStation = stationByName.get(srcStationName) || baseStationByName.get(srcStationName);
    const tgtStation = stationByName.get(tgtStationName) || baseStationByName.get(tgtStationName);
    if (!srcStation || !tgtStation) continue;
    const source = idOf(srcStation);
    const target = idOf(tgtStation);
    if (source === target) continue;

    const relation = link.relation || "站间协作";
    if (!expandedSet.has(relation)) {
      const bundleKey = `${relation}::${source}::${target}`;
      const existing = bundles.get(bundleKey);
      if (existing) existing.items.push(entry);
      else bundles.set(bundleKey, { relation, source, target, items: [entry] });
      continue;
    }

    const hasDiag = diagnostics.some(d => d.link_id === id);
    const isHighlighted = view.selected_link === id || highlightedLinkIds.has(id);
    const stroke = hasDiag
      ? COLORS.removed
      : diff === "added"
        ? COLORS.added
        : diff === "modified"
          ? COLORS.modified
          : diff === "removed"
            ? COLORS.removed
            : COLORS[link.role] || COLORS.data;
    const isDimmedEdge = hasSelection && !highlightedLinkIds.has(id) && !diff && !hasDiag;

    edges.push({
      id: `link:${id}`,
      source,
      target,
      sourceHandle: source.startsWith("station:") ? srcPort : "external-out",
      targetHandle: target.startsWith("station:") ? tgtPort : "external-in",
      label: `[${ROLE_LABELS[link.role]}] ${relation} · ${srcPort}→${tgtPort} (写:${srcStationName})`,
      animated: diff === "added" || diff === "modified",
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
      data: { kind: "link", linkId: id, relation },
      style: {
        stroke,
        strokeWidth: isHighlighted ? 3 : 2,
        strokeDasharray: diff === "removed" || link.role === "data" ? "5 4" : undefined,
        opacity: isDimmedEdge ? 0.28 : 1,
      },
      labelStyle: { fill: stroke, fontSize: 10, fontWeight: isHighlighted ? 700 : 500 },
    });
  }

  for (const [bundleKey, bundle] of bundles) {
    const anyAdded = bundle.items.some(i => i.diff === "added");
    const anyModified = bundle.items.some(i => i.diff === "modified");
    const anyRemoved = bundle.items.some(i => i.diff === "removed");
    const anyHighlighted = bundle.items.some(i => highlightedLinkIds.has(i.id) || view.selected_link === i.id);
    const anyDiag = bundle.items.some(i => diagnostics.some(d => d.link_id === i.id));

    const stroke = anyDiag
      ? COLORS.removed
      : anyAdded
        ? COLORS.added
        : anyModified
          ? COLORS.modified
          : anyRemoved
            ? COLORS.removed
            : COLORS.sequence;
    const isDimmedEdge = hasSelection && !anyHighlighted && !anyAdded && !anyModified && !anyRemoved;

    edges.push({
      id: `bundle:${bundleKey}`,
      source: bundle.source,
      target: bundle.target,
      sourceHandle: "external-out",
      targetHandle: "external-in",
      label: `${bundle.relation} (${bundle.items.length}条 · 点击展开)`,
      animated: anyAdded || anyModified,
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
      data: { kind: "bundle", relation: bundle.relation, linkId: bundle.items[0]?.id },
      style: {
        stroke,
        strokeWidth: anyHighlighted ? 3.2 : 2.5,
        strokeDasharray: anyRemoved ? "5 4" : undefined,
        opacity: isDimmedEdge ? 0.25 : 1,
      },
      labelStyle: { fill: stroke, fontSize: 11, fontWeight: 600 },
    });
  }

  // 7. IO.* and Host.* reference edges
  const seenIoEdges = new Set<string>();
  for (const [reference, detail] of Object.entries(project.references || {})) {
    if (reference.startsWith("IO.")) {
      const signalName = reference.slice(3);
      const signal = project.signals[signalName];
      const source = signal?.station !== undefined ? `interface:${signal.station}` : "";
      if (!source || !nodes.some(node => node.id === source)) continue;
      for (const sid of new Set(detail.uses.map(use => use.station))) {
        const targetStation = stationByName.get(sid);
        if (!targetStation) continue;
        const target = idOf(targetStation);
        const edgeId = `signal:${signalName}:${target}`;
        if (seenIoEdges.has(edgeId)) continue;
        seenIoEdges.add(edgeId);
        const activeEdge = !hasSelection || sid === selectedStation;
        edges.push({
          id: edgeId,
          source,
          target,
          sourceHandle: "source",
          targetHandle: "external-in",
          label: signal.label || signalName,
          style: { stroke: COLORS.data, strokeDasharray: "4 5", strokeWidth: 1.2, opacity: activeEdge ? 0.85 : 0.2 },
          labelStyle: { fill: COLORS.data, fontSize: 9 },
          data: { kind: "io", reference, onSelect: () => onSelectLinkInternal(edgeId) },
        });
      }
    } else if (showHostEdges && reference.startsWith("Host.") && nodes.some(n => n.id === "host:main")) {
      for (const sid of new Set(detail.uses.map(u => u.station))) {
        const targetStation = stationByName.get(sid);
        if (!targetStation) continue;
        const target = idOf(targetStation);
        const edgeId = `host-ref:${target}`;
        if (seenIoEdges.has(edgeId)) continue;
        seenIoEdges.add(edgeId);
        const activeEdge = !hasSelection || sid === selectedStation;
        edges.push({
          id: edgeId,
          source: "host:main",
          target,
          sourceHandle: "source",
          targetHandle: "external-in",
          label: "Host 引用",
          style: { stroke: COLORS.call, strokeDasharray: "3 4", strokeWidth: 1.2, opacity: activeEdge ? 0.8 : 0.2 },
          labelStyle: { fill: COLORS.call, fontSize: 9 },
        });
      }
    }
  }

  return { nodes, edges, expandedRelations };
}

function computeStepGraph(
  props: BlueprintCanvasProps,
  connectingActive: boolean,
  expandedFlowNodes: Record<string, boolean>,
  setExpandedFlowNode: (key: string, expanded: boolean) => void,
): { nodes: Node[]; edges: Edge[]; station: BlueprintStation | null } {
  const { project, baseProject, view, proposal, scan, diagnostics = [] } = props;
  const station = project.stations.find(item => item.station === view.station) || null;
  if (!station) return { nodes: [], edges: [], station: null };

  const baseStation = baseProject?.stations.find(item => item.station === station.station) || null;
  const collapsed = new Set(view.collapsed || []);

  // Subflow grouping & hiding
  const sortedSeqs = Object.entries(station.sequences || {}).sort((a, b) => a[1] - b[1]);
  const hiddenToSubflow = new Map<number, string>();
  const subflowInfo = new Map<
    string,
    { seqName: string; startStep: number; steps: StationStep[]; callers: number[]; hasReturn: boolean }
  >();

  sortedSeqs.forEach(([seqName, start], idx) => {
    const key = `${station.station}:${seqName}`;
    if (!collapsed.has(key)) return;
    const nextSeqStart = sortedSeqs[idx + 1]?.[1] ?? start + 20;
    const upperBound = Math.min(nextSeqStart, start + 30);
    const members = station.steps.filter(s => s.step >= start && s.step < upperBound);
    if (!members.length) return;
    const subflowId = `subflow:${station.station}:${seqName}`;
    for (const m of members) hiddenToSubflow.set(m.step, subflowId);
    subflowInfo.set(subflowId, {
      seqName,
      startStep: start,
      steps: members,
      callers: station.steps.filter(s => s.call === seqName && !hiddenToSubflow.has(s.step)).map(s => s.step),
      hasReturn: members.some(m => m.return),
    });
  });

  // Composite flow-node folding (default collapsed into composite group unless expanded or selected step inside)
  const hiddenToFlowGroup = new Map<number, string>();
  const stepToFlowNode = new Map<number, NonNullable<BlueprintStation["flow_nodes"]>[number]>();
  const flowGroups: {
    id: string;
    fn: NonNullable<BlueprintStation["flow_nodes"]>[number];
    steps: StationStep[];
  }[] = [];

  for (const fn of station.flow_nodes || []) {
    const [lo, hi] = fn.step_range || [0, 0];
    const members = station.steps.filter((s) => s.step >= lo && s.step <= hi && s.step !== 999);
    for (const m of members) stepToFlowNode.set(m.step, fn);
    if (!members.length) continue;
    const expandKey = `${station.station}:${fn.id}`;
    const hasSelectedInside = view.selected_step != null && members.some((m) => m.step === view.selected_step);
    const isExpanded = Boolean(expandedFlowNodes[expandKey] ?? hasSelectedInside);
    if (!isExpanded && !fn.detached) {
      const groupId = `flowGroup:${station.station}:${fn.id}`;
      for (const m of members) hiddenToFlowGroup.set(m.step, groupId);
      flowGroups.push({ id: groupId, fn, steps: members });
    }
  }

  // Diff sets at step level
  const addedSteps = new Set<number>(
    (proposal?.graph_diff?.added_steps || []).filter(s => s.station === station.station).map(s => s.step),
  );
  const removedSteps = new Set<number>(
    (proposal?.graph_diff?.removed_steps || []).filter(s => s.station === station.station).map(s => s.step),
  );
  const modifiedStepNotes = new Map<number, string[]>();
  for (const mod of proposal?.graph_diff?.modified_steps || []) {
    if (mod.station !== station.station) continue;
    const notes = (mod.changes || []).map(c =>
      `${c.label || c.field}: ${c.before ?? "空"} → ${c.after ?? "空"}`,
    );
    modifiedStepNotes.set(mod.step, notes);
  }
  for (const nid of proposal?.graph_diff?.added_nodes || []) {
    const m = nid.match(/(?:^|:)step:(\d+)$/);
    if (m) addedSteps.add(Number(m[1]));
  }
  for (const nid of proposal?.graph_diff?.modified_nodes || []) {
    const m = nid.match(/(?:^|:)step:(\d+)$/);
    if (m && !modifiedStepNotes.has(Number(m[1]))) modifiedStepNotes.set(Number(m[1]), ["候选修改"]);
  }
  for (const nid of proposal?.graph_diff?.removed_nodes || []) {
    const m = nid.match(/(?:^|:)step:(\d+)$/);
    if (m) removedSteps.add(Number(m[1]));
  }

  if (proposal && baseStation) {
    const baseStepMap = new Map(baseStation.steps.map(s => [s.step, s]));
    const currStepMap = new Map(station.steps.map(s => [s.step, s]));
    for (const s of station.steps) {
      const prev = baseStepMap.get(s.step);
      if (!prev) addedSteps.add(s.step);
      else if (JSON.stringify(prev) !== JSON.stringify(s)) {
        const computed = diffStepFields(prev, s);
        const existing = modifiedStepNotes.get(s.step) || [];
        modifiedStepNotes.set(s.step, existing.length ? existing : computed);
      }
    }
    for (const prev of baseStation.steps) {
      if (!currStepMap.has(prev.step)) removedSteps.add(prev.step);
    }
  } else if (proposal?.operation.station === station.station && typeof proposal.operation.step === "number") {
    const targetStep = proposal.operation.step;
    if (!modifiedStepNotes.has(targetStep)) {
      const opChanges = proposal.operation.changes as Record<string, unknown> | undefined;
      const notes = opChanges
        ? Object.entries(opChanges).map(([k, v]) => `${k} → ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
        : ["候选修改"];
      modifiedStepNotes.set(targetStep, notes);
    }
  }

  const visibleStepsUnfiltered = station.steps.filter(
    step => !hiddenToSubflow.has(step.step) && !hiddenToFlowGroup.has(step.step),
  );
  const removedGhostSteps = baseStation
    ? baseStation.steps.filter(s => removedSteps.has(s.step) && !hiddenToSubflow.has(s.step) && !hiddenToFlowGroup.has(s.step))
    : [];

  // Optional branch filter in station Flowchart
  let allowedStepSet: Set<number> | null = null;
  if (props.branchFilter != null) {
    const branchGroup = groups(station).find((g) => g.entry === props.branchFilter);
    if (branchGroup) {
      allowedStepSet = new Set<number>(branchGroup.steps.map((s) => s.step));
      const initial = station.initial_step ?? station.steps[0]?.step;
      if (initial != null) allowedStepSet.add(initial);
      for (const s of branchGroup.steps) {
        if (s.on_timeout?.goto != null) allowedStepSet.add(s.on_timeout.goto);
      }
    }
  }

  const visibleSteps = allowedStepSet
    ? visibleStepsUnfiltered.filter((s) => allowedStepSet!.has(s.step))
    : visibleStepsUnfiltered;
  const filteredFlowGroups = allowedStepSet
    ? flowGroups.filter((fg) => fg.steps.some((s) => allowedStepSet!.has(s.step)))
    : flowGroups;

  const expectedNodeIds = new Set<string>([
    ...filteredFlowGroups.map((fg) => fg.id),
    ...(allowedStepSet
      ? Array.from(subflowInfo.entries())
          .filter(([, info]) => info.steps.some((s) => allowedStepSet!.has(s.step)))
          .map(([id]) => id)
      : Array.from(subflowInfo.keys())),
    ...visibleSteps.map((s) => `step:${s.step}`),
    ...removedGhostSteps.map((s) => `step:${s.step}`),
  ]);
  const layoutPositions = computeStationFlowLayout(
    station,
    expectedNodeIds,
    hiddenToFlowGroup,
    hiddenToSubflow,
  );

  const scanStation = scan?.stations[station.station];
  const nodes: Node[] = [];

  // Composite FlowGroupNodes
  for (const fg of filteredFlowGroups) {
    const posKey = `${station.station}:${fg.id}`;
    const pos = view.positions?.[posKey] || layoutPositions.get(fg.id) || { x: 60, y: 230 };
    const activeInGroup = fg.steps.some((s) => scanStation?.step === s.step);
    const blockedInGroup = activeInGroup && (scanStation?.state === "fault" || scanStationBlocked(scanStation));
    const hasDiff = fg.steps.some((s) => addedSteps.has(s.step) || modifiedStepNotes.has(s.step));
    const badge = fg.fn.template.includes("pick")
      ? `STD-PICK v${fg.fn.version}`
      : fg.fn.template.includes("place")
        ? `STD-PLACE v${fg.fn.version}`
        : `${fg.fn.template} v${fg.fn.version}`;
    const expandKey = `${station.station}:${fg.fn.id}`;
    nodes.push({
      id: fg.id,
      type: "flowGroup",
      position: pos,
      data: {
        station: station.station,
        nodeId: fg.fn.id,
        badge,
        label: fg.fn.label || badge,
        peerStation: fg.fn.peer_station,
        stepRange: fg.fn.step_range,
        stepCount: fg.steps.length,
        detached: fg.fn.detached,
        active: activeInGroup,
        blocked: blockedInGroup,
        diff: hasDiff ? "modified" : undefined,
        onExpand: () => setExpandedFlowNode(expandKey, true),
        onTune: props.onTuneFlowNode ? () => props.onTuneFlowNode?.(station.station, fg.fn.id) : undefined,
      } satisfies FlowGroupNodeData,
    });
  }

  // SubflowNodes
  for (const [subflowId, info] of subflowInfo) {
    if (!expectedNodeIds.has(subflowId)) continue;
    const posKey = `${station.station}:${subflowId}`;
    const pos = view.positions?.[posKey] || layoutPositions.get(subflowId) || { x: 60, y: 230 };
    const activeInSubflow = info.steps.some(s => scanStation?.step === s.step);
    const blockedInSubflow = activeInSubflow && (scanStation?.state === "fault" || scanStationBlocked(scanStation));
    const hasDiff = info.steps.some(s => addedSteps.has(s.step) || modifiedStepNotes.has(s.step));
    nodes.push({
      id: subflowId,
      type: "subflow",
      position: pos,
      data: {
        station: station.station,
        stationTitle: stationLabel(station),
        seqName: info.seqName,
        startStep: info.startStep,
        stepCount: info.steps.length,
        callers: info.callers,
        hasReturn: info.hasReturn,
        active: activeInSubflow,
        blocked: blockedInSubflow,
        diff: hasDiff ? "modified" : undefined,
        onExpand: () =>
          props.onView((prev) => ({
            ...prev,
            collapsed: (prev.collapsed || []).filter(c => c !== `${station.station}:${info.seqName}`),
          })),
      } satisfies SubflowNodeData,
    });
  }

  // Visible & Removed StepNodes
  const allStepsToRender: { step: StationStep; diff?: DiffKind }[] = [
    ...visibleSteps.map(step => ({
      step,
      diff: (addedSteps.has(step.step)
        ? "added"
        : modifiedStepNotes.has(step.step)
          ? "modified"
          : undefined) as DiffKind | undefined,
    })),
    ...removedGhostSteps.map(step => ({ step, diff: "removed" as DiffKind })),
  ];

  const initialStepNo = station.initial_step ?? station.steps[0]?.step;
  allStepsToRender.forEach(({ step, diff }) => {
    const id = `step:${step.step}`;
    const posKey = `${station.station}:${id}`;
    const pos = view.positions?.[posKey] || layoutPositions.get(id) || { x: 60, y: 230 };
    const refs = extractStepRefs(step).map(ref => ({ ref, count: refCountInProject(project, ref) }));
    const isActive = scanStation?.step === step.step;
    const owningFlow = stepToFlowNode.get(step.step);
    const flowExpandKey = owningFlow ? `${station.station}:${owningFlow.id}` : "";
    const isFirstFlowStep = owningFlow ? step.step === owningFlow.step_range[0] : false;
    const flowLocked = owningFlow ? !owningFlow.detached && (owningFlow.locked_steps || []).includes(step.step) : false;
    const isEntry = step.step === initialStepNo;
    const isDispatcher = step.when.length > 0;
    const isFaultStep = step.step === station.fault_step || step.step === station.stop_step || step.step === 999;
    nodes.push({
      id,
      type: "step",
      position: pos,
      data: {
        station: station.station,
        step,
        isEntry,
        isDispatcher,
        isFaultStep,
        readableName: readable(station, step.name),
        readableWait: step.wait ? readable(station, step.wait) : undefined,
        readableDo: step.do.length ? readable(station, summarizeStatements(step.do)) : undefined,
        readableThen: step.then.length ? readable(station, summarizeStatements(step.then)) : undefined,
        readableWhenIfs: step.when.map((h) => readable(station, h.if)),
        onInsertAfter: props.onInsertStepAfter ? () => props.onInsertStepAfter?.(step.step) : undefined,
        active: isActive,
        selected: view.selected_step === step.step,
        diff,
        diffNotes: modifiedStepNotes.get(step.step) || [],
        observed: isActive ? scanStation?.condition?.observed : undefined,
        condition: isActive ? scanStation?.condition : undefined,
        blocked: isActive && scanStation ? scanStationBlocked(scanStation) : undefined,
        fault: isActive && scanStation ? scanStation.state === "fault" : undefined,
        alarm: isActive && scanStation?.alarm ? scanStation.alarm : undefined,
        refs,
        diagnostics: diagnostics.filter(d => d.station === station.station && d.step === step.step),
        connectingActive,
        compatibleIn: connectingActive && diff !== "removed",
        flowManaged: Boolean(owningFlow),
        flowLocked,
        flowDetached: Boolean(owningFlow?.detached),
        onCollapseFlow:
          owningFlow && !owningFlow.detached && isFirstFlowStep
            ? () => setExpandedFlowNode(flowExpandKey, false)
            : undefined,
        onTuneFlow:
          owningFlow && !owningFlow.detached && props.onTuneFlowNode
            ? () => props.onTuneFlowNode?.(station.station, owningFlow.id)
            : undefined,
        onStep: props.onStep,
        onLocate: props.onLocate,
      } satisfies StepNodeData,
    });
  });

  // Step & Subflow Edge Routing
  const visibleNodeIds = new Set(nodes.map(n => n.id));
  const resolveNodeId = (stepNum: number | undefined): string | null => {
    if (stepNum === undefined) return null;
    const fgId = hiddenToFlowGroup.get(stepNum);
    if (fgId && visibleNodeIds.has(fgId)) return fgId;
    const subId = hiddenToSubflow.get(stepNum);
    if (subId && visibleNodeIds.has(subId)) return subId;
    const stepId = `step:${stepNum}`;
    return visibleNodeIds.has(stepId) ? stepId : null;
  };

  const baseStepByNum = new Map((baseStation?.steps || []).map(s => [s.step, s]));
  const edges: Edge[] = [];
  const seenEdgeKeys = new Set<string>();

  const pushEdge = (
    id: string,
    source: string | null,
    target: string | null,
    sourceHandle: string,
    label: string,
    kind: "sequence" | "branch" | "call" | "timeout",
    diff?: DiffKind,
    sourceStepNo?: number,
    isReturnToIdle?: boolean,
  ) => {
    if (!source || !target || source === target) return;
    const dedupKey = `${source}->${target}:${kind}:${label}`;
    if (source.startsWith("subflow:") || target.startsWith("subflow:")) {
      if (seenEdgeKeys.has(`${source}->${target}:${kind}`)) return;
      seenEdgeKeys.add(`${source}->${target}:${kind}`);
    } else {
      if (seenEdgeKeys.has(dedupKey)) return;
      seenEdgeKeys.add(dedupKey);
    }
    const stroke = diff === "added"
      ? COLORS.added
      : diff === "modified"
        ? COLORS.modified
        : diff === "removed"
          ? COLORS.removed
          : isReturnToIdle
            ? "#94a3b8"
            : COLORS[kind];
    const useInsertEdge =
      kind === "sequence" &&
      !isReturnToIdle &&
      !diff &&
      sourceStepNo != null &&
      Boolean(props.onInsertStepAfter);
    edges.push({
      id,
      source,
      target,
      sourceHandle,
      targetHandle: "in",
      type: useInsertEdge ? "flowInsert" : "smoothstep",
      label,
      animated: diff === "added" || diff === "modified",
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
      style: {
        stroke,
        strokeWidth: kind === "sequence" && !isReturnToIdle ? 2 : 1.5,
        strokeDasharray: diff === "removed" || kind === "branch" || kind === "timeout" || isReturnToIdle ? "5 4" : undefined,
        opacity: isReturnToIdle ? 0.72 : 1,
      },
      labelStyle: { fill: stroke, fontSize: 10 },
      data: useInsertEdge
        ? { afterStep: sourceStepNo, onInsertAfter: props.onInsertStepAfter }
        : undefined,
    });
  };

  for (const step of station.steps) {
    const src = resolveNodeId(step.step);
    const prev = baseStepByNum.get(step.step);

    if (step.next != null) {
      const nextDiff: DiffKind | undefined = proposal && baseStation
        ? !prev
          ? "added"
          : prev.next !== step.next
            ? "modified"
            : undefined
        : undefined;
      const isReturn = step.next === initialStepNo && step.step !== initialStepNo;
      pushEdge(
        `next:${step.step}`,
        src,
        resolveNodeId(step.next),
        "next",
        isReturn
          ? "↩ 返回待命"
          : step.wait
            ? `满足 ${readable(station, step.wait)}`
            : "顺序执行",
        "sequence",
        nextDiff,
        step.step,
        isReturn,
      );
    }
    if (prev?.next != null && prev.next !== step.next && proposal && baseStation) {
      pushEdge(`removed-next:${step.step}`, src, resolveNodeId(prev.next), "next", `原顺序 → ${prev.next}`, "sequence", "removed");
    }

    if (step.call && station.sequences[step.call] !== undefined) {
      const subId = `subflow:${station.station}:${step.call}`;
      const callTarget = visibleNodeIds.has(subId) ? subId : resolveNodeId(station.sequences[step.call]);
      pushEdge(`call:${step.step}`, src, callTarget, "call", `调用 ${step.call}`, "call");
    }

    step.when.forEach((handler, idx) => {
      if (handler.goto != null) {
        pushEdge(
          `branch:${step.step}:${idx}`,
          src,
          resolveNodeId(handler.goto),
          "branch",
          `${idx + 1} · ${readable(station, handler.if)}`,
          "branch",
        );
      } else if (handler.call && station.sequences[handler.call] !== undefined) {
        const subId = `subflow:${station.station}:${handler.call}`;
        const callTarget = visibleNodeIds.has(subId) ? subId : resolveNodeId(station.sequences[handler.call]);
        pushEdge(`branch-call:${step.step}:${idx}`, src, callTarget, "branch", `${idx + 1} · 调用 ${handler.call}`, "call");
      }
    });

    if (step.timeout_ms != null && step.on_timeout?.goto != null) {
      pushEdge(
        `timeout:${step.step}`,
        src,
        resolveNodeId(step.on_timeout.goto),
        "timeout",
        `超时 ${step.timeout_ms}ms → ${step.on_timeout.goto}`,
        "timeout",
      );
    }
  }

  return { nodes, edges, station };
}

type Box = { left: number; right: number; top: number; bottom: number };

/**
 * 下一帧执行；动画帧被节流（页面在后台）时 80ms 后照样执行。视口修正不能卡在等帧上。
 * 返回取消函数。
 */
function nextFrame(callback: () => void): () => void {
  let done = false;
  const run = () => {
    if (done) return;
    done = true;
    window.clearTimeout(timer);
    callback();
  };
  const frame = window.requestAnimationFrame(run);
  const timer = window.setTimeout(run, 80);
  return () => {
    done = true;
    window.cancelAnimationFrame(frame);
    window.clearTimeout(timer);
  };
}

/**
 * 工站节点是否全部完整落在画布内（留 1px 给边框取整）。
 * 工站节点是进入工站的入口：露不全就意味着标题和「进入步序」点不到。
 */
export function stationBoxesInside(frame: Box, boxes: Box[]): boolean {
  return boxes.every(
    box =>
      box.left >= frame.left - 1 &&
      box.right <= frame.right + 1 &&
      box.top >= frame.top - 1 &&
      box.bottom <= frame.bottom + 1,
  );
}

/**
 * 等画布和节点都量出尺寸（最多约 7 秒），返回画布的尺寸。
 * 节点没量完就做整体适配，会按残缺的范围去算缩放（直接顶到最大缩放）。
 */
async function waitForCanvasLayout(
  reactFlow: ReactFlowInstance,
  canvas: HTMLElement | null,
  cancelled: () => boolean,
): Promise<DOMRect | null> {
  let frame = canvas?.getBoundingClientRect() ?? null;
  for (let tick = 0; tick < 90 && !cancelled(); tick += 1) {
    const nodes = reactFlow.getNodes();
    const measured = nodes.length > 0 && nodes.every(node => node.measured?.width && node.measured?.height);
    if (measured && frame && frame.width > 0 && frame.height > 0) break;
    await new Promise<void>(resolve => nextFrame(resolve));
    frame = canvas?.getBoundingClientRect() ?? null;
  }
  return frame;
}

/** 工站节点是否全部完整落在画布内；没有工站节点时视为露全。 */
function stationNodesFullyVisible(canvas: HTMLElement | null): boolean {
  const frame = canvas?.getBoundingClientRect();
  const boxes = Array.from(canvas?.querySelectorAll<HTMLElement>(".bp-node--station") ?? []).map(node =>
    node.getBoundingClientRect(),
  );
  if (!canvas || !frame || boxes.length === 0) return true;
  return stationBoxesInside(frame, boxes);
}

const CANVAS_MIN_ZOOM = 0.2;
const CANVAS_MAX_ZOOM = 2;
/** 工站步序图的最低可读缩放：几十步的步序图整体适配会缩到 20%，节点小得看不清也点不中。 */
const READABLE_ZOOM = 0.8;
/** 低于这个缩放的步序图同样看不清，恢复保存的视口时不再沿用。 */
const UNREADABLE_BELOW = 0.6;
const READABLE_MARGIN = 24;
const FIT_PADDING = 0.16;

/** 整体适配的视口。项目总图允许缩到最小缩放；工站步序图保持可读缩放。 */
function fittedViewport(bounds: Rect, frame: { width: number; height: number }, stationLevel: boolean): Viewport {
  return getViewportForBounds(
    bounds,
    frame.width,
    frame.height,
    stationLevel ? READABLE_ZOOM : CANVAS_MIN_ZOOM,
    stationLevel ? 1 : CANVAS_MAX_ZOOM,
    FIT_PADDING,
  );
}

/**
 * 工站步序图的打开位置：整体放得下就沿用整体适配（返回 null）；
 * 放不下时保持可读缩放，对齐到入口步（给了要聚焦的步就居中到它），其余部分靠滚动浏览。
 */
export function readableViewport(args: {
  frame: { width: number; height: number };
  bounds: { x: number; y: number; width: number; height: number };
  zoom: number;
  focus?: { x: number; y: number; width: number; height: number } | null;
}): Viewport | null {
  const { frame, bounds, zoom, focus } = args;
  const contentW = bounds.width * zoom;
  const contentH = bounds.height * zoom;
  if (!focus && contentW <= frame.width && contentH <= frame.height) return null;
  const anchorX = focus ? focus.x + focus.width / 2 : bounds.x;
  const anchorY = focus ? focus.y + focus.height / 2 : bounds.y;
  const screenX = focus ? frame.width / 2 : contentW <= frame.width ? (frame.width - contentW) / 2 : READABLE_MARGIN;
  const screenY = focus ? frame.height / 2 : READABLE_MARGIN;
  return { x: screenX - anchorX * zoom, y: screenY - anchorY * zoom, zoom };
}

export function isTargetPortOccupied(
  project: BlueprintProject,
  targetStation: string,
  targetPort: string,
): boolean {
  const full = `${targetStation}.${targetPort}`;
  return Object.values(project.links || {}).some((lk) => lk.target === full);
}

export function suggestFreePortName(
  station: BlueprintStation | undefined,
  prefix: string,
): string {
  const ports = station?.ports || {};
  const clean = prefix.replace(/[^A-Za-z0-9_]/g, "_") || "Port";
  if (!(clean in ports)) return clean;
  for (let i = 2; i < 100; i += 1) {
    const cand = `${clean}_${i}`;
    if (!(cand in ports)) return cand;
  }
  return `${clean}_${Date.now().toString(36)}`;
}

export function planStationBatchConnectionOp(args: {
  project: BlueprintProject;
  sourceStation: string;
  sourcePort: string;
  needCreateSourcePort: boolean;
  targetStation: string;
  targetPort: string;
  needCreateTargetPort: boolean;
  portType?: string;
  role: "data" | "request" | "ack";
  relation?: string;
}): Record<string, unknown> {
  const {
    sourceStation,
    sourcePort,
    needCreateSourcePort,
    targetStation,
    targetPort,
    needCreateTargetPort,
    portType = "Bool",
    role,
    relation = "工站协作",
  } = args;
  const ops: Record<string, unknown>[] = [];
  if (needCreateSourcePort) {
    ops.push({
      kind: "upsert_port",
      station: sourceStation,
      name: sourcePort,
      direction: "out",
      type: portType,
      label: sourcePort,
    });
  }
  if (needCreateTargetPort) {
    ops.push({
      kind: "upsert_port",
      station: targetStation,
      name: targetPort,
      direction: "in",
      type: portType,
      label: targetPort,
    });
  }
  const linkOp: Record<string, unknown> = {
    kind: "link",
    id: `Link_${Date.now().toString(36)}`,
    source: `${sourceStation}.${sourcePort}`,
    target: `${targetStation}.${targetPort}`,
    relation: relation.trim() || "工站协作",
    role,
  };
  if (!ops.length) return linkOp;
  ops.push(linkOp);
  return {
    kind: "batch",
    operations: ops,
    prompt: `为 ${sourceStation} → ${targetStation} 创建端口并建立 ${role} 连接`,
  };
}

export function buildSfcBranchEditOp(
  station: BlueprintStation,
  fromStep: number,
  toStep: number,
  condition: string,
): Record<string, unknown> {
  const stepObj = station.steps.find((s) => s.step === fromStep);
  const existingWhen = (stepObj?.when || []).map((h) => {
    const out: Record<string, unknown> = { if: h.if };
    if (h.do?.length) out.do = h.do;
    if (h.alarm) out.alarm = h.alarm;
    if (h.goto != null) out.goto = h.goto;
    if (h.call) out.call = h.call;
    if (h.return != null) out.return = h.return;
    return out;
  });
  const nextWhen = [...existingWhen, { if: condition.trim(), goto: toStep }];
  return {
    kind: "edit_step",
    station: station.station,
    step: fromStep,
    changes: { when: nextWhen },
    prompt: `在 ${station.station} 步骤 ${fromStep} 添加分支跳转 → 步骤 ${toStep}（条件：${condition.trim()}）`,
  };
}

function BlueprintCanvasInner(props: BlueprintCanvasProps) {
  const {
    project,
    baseProject,
    view,
    proposal,
    scan,
    replayMeta,
    objectStates,
    diagnostics,
    onView,
    onEnter,
    onStep,
    onOpenStep,
    onSelectStation,
    onSelectLink,
    onTuneFlowNode,
    onInsertStepAfter,
    branchFilter,
    onConnect,
    onPropose,
    onLocate,
    relayoutSignal,
    fitSignal,
    refitSignal,
    stationIoStats,
    onGoBinding,
  } = props;
  const reactFlow = useReactFlow();
  const [localSelectedStation, setLocalSelectedStation] = useState<string | undefined>(undefined);
  const [localSelectedPort, setLocalSelectedPort] = useState<string | undefined>(undefined);
  const [connectingFrom, setConnectingFrom] = useState<OnConnectStartParams | null>(null);
  const [connectError, setConnectError] = useState<{ message: string; x: number; y: number } | null>(null);
  const [pendingStationConnect, setPendingStationConnect] = useState<{
    sourceStation: string;
    targetStation: string;
    sourcePort: string;
    needCreateSourcePort: boolean;
    targetPort: string;
    needCreateTargetPort: boolean;
    portType: string;
    role: "data" | "request" | "ack";
    relation: string;
    reasonText: string;
  } | null>(null);
  const [pendingBranchConnect, setPendingBranchConnect] = useState<{
    stationId: string;
    fromStep: number;
    toStep: number;
    condition: string;
  } | null>(null);
  const [showHostEdges, setShowHostEdges] = useState(false);
  const [guardsOpen, setGuardsOpen] = useState(false);
  const [expandedFlowNodes, setExpandedFlowNodes] = useState<Record<string, boolean>>({});
  const setExpandedFlowNode = useCallback((key: string, expanded: boolean) => {
    setExpandedFlowNodes((prev) => ({ ...prev, [key]: expanded }));
  }, []);
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const lastViewKeyRef = useRef<string>("");
  const lastRelayoutRef = useRef<number | undefined>(relayoutSignal);
  const draggingNodeIdsRef = useRef<Set<string>>(new Set());

  const selectedStation = view.selected_station ?? localSelectedStation;
  const selectedPort = view.selected_port ?? localSelectedPort;

  // Auto-fold large / multi-region projects on first open without touching spec
  useEffect(() => {
    if (view.level === "station" || view.auto_folded_initialized || project.stations.length === 0) return;
    const regions = Array.from(new Set(project.stations.map(s => s.region).filter((r): r is string => Boolean(r))));
    if ((project.stations.length >= 6 || regions.length >= 2) && regions.length > 0) {
      onView((prev) => {
        if (prev.auto_folded_initialized) return prev;
        const merged = Array.from(new Set([...(prev.collapsed || []), ...regions]));
        return { ...prev, collapsed: merged, auto_folded_initialized: true };
      });
    } else {
      onView((prev) => (prev.auto_folded_initialized ? prev : { ...prev, auto_folded_initialized: true }));
    }
  }, [project.stations, view.level, view.auto_folded_initialized, onView]);

  const handleSelectStation = useCallback(
    (station: string, port?: string) => {
      setLocalSelectedStation(station);
      setLocalSelectedPort(port);
      if (onSelectStation) {
        onSelectStation(station, port);
      } else {
        onView((prev) => ({ ...prev, selected_station: station, selected_port: port }));
      }
    },
    [onSelectStation, onView],
  );

  const handleSelectLink = useCallback(
    (linkId: string) => {
      if (onSelectLink) onSelectLink(linkId);
      else onView((prev) => ({ ...prev, selected_link: linkId }));
    },
    [onSelectLink, onView],
  );

  const validateConnection = useCallback(
    (connection: Connection): { valid: boolean; reason?: string; code?: "occupied" | "needs_port" } => {
      if (!connection.source || !connection.target) {
        return { valid: false, reason: "请选择有效的起点和终点" };
      }
      if (view.level === "station") {
        if (!connection.source.startsWith("step:") || !connection.target.startsWith("step:")) {
          return { valid: false, reason: "只能连接到具体执行步骤" };
        }
        if (connection.source === connection.target) {
          return { valid: false, reason: "步骤不能直接连接到自身" };
        }
        if (
          (connection.sourceHandle !== "next" && connection.sourceHandle !== "branch") ||
          connection.targetHandle !== "in"
        ) {
          return { valid: false, reason: "只能从步骤顺序出口 (next) 或条件分支 (branch) 连接到目标步骤入口 (in)" };
        }
        return { valid: true };
      }

      if (!connection.source.startsWith("station:") || !connection.target.startsWith("station:")) {
        return { valid: false, reason: "只能在可执行工站端口之间建立连接" };
      }
      if (connection.source === connection.target) {
        return { valid: false, reason: "不能连接到同一工站" };
      }
      const srcName = connection.source.replace("station:", "");
      const tgtName = connection.target.replace("station:", "");
      const srcStation = project.stations.find(s => s.station === srcName);
      const tgtStation = project.stations.find(s => s.station === tgtName);
      const fromPort = srcStation?.ports[connection.sourceHandle || ""];
      const toPort = tgtStation?.ports[connection.targetHandle || ""];
      if (!fromPort || !toPort) {
        return { valid: false, code: "needs_port", reason: "目标或源工站缺少具体端口，将通过批量建端口并连线完成连接" };
      }
      if (fromPort.direction !== "out" || toPort.direction !== "in") {
        return { valid: false, reason: "只能从输出端连接到输入端" };
      }
      if (fromPort.type !== toPort.type) {
        return { valid: false, reason: `类型不匹配：${fromPort.type} 不能连 ${toPort.type}` };
      }
      if (isTargetPortOccupied(project, tgtName, connection.targetHandle || "")) {
        return {
          valid: false,
          code: "occupied",
          reason: `输入端口 ${tgtName}.${connection.targetHandle} 已被占用，将新建输入端口并连线以避免 multi_writer 冲突`,
        };
      }
      return { valid: true };
    },
    [project, view.level],
  );

  const compatibleHandles = useMemo(() => {
    if (!connectingFrom || !connectingFrom.nodeId || !connectingFrom.handleId) return null;
    const set = new Set<string>();
    if (view.level === "station") {
      if (
        connectingFrom.nodeId.startsWith("step:") &&
        (connectingFrom.handleId === "next" || connectingFrom.handleId === "branch")
      ) {
        const curSt = project.stations.find((s) => s.station === view.station);
        for (const stStep of curSt?.steps || []) {
          const nid = `step:${stStep.step}`;
          if (nid !== connectingFrom.nodeId) set.add(`${nid}:in`);
        }
      }
      return set;
    }
    if (!connectingFrom.nodeId.startsWith("station:")) return set;
    const srcName = connectingFrom.nodeId.replace("station:", "");
    const srcPort = project.stations.find(s => s.station === srcName)?.ports[connectingFrom.handleId];
    const isExternalOut = connectingFrom.handleId === "external-out";
    if (!isExternalOut && (!srcPort || srcPort.direction !== "out")) return set;
    for (const st of project.stations) {
      if (st.station === srcName) continue;
      set.add(`station:${st.station}:external-in`);
      for (const [pName, p] of Object.entries(st.ports || {})) {
        if (p.direction === "in" && (isExternalOut || p.type === srcPort?.type)) {
          set.add(`station:${st.station}:${pName}`);
        }
      }
    }
    return set;
  }, [connectingFrom, project.stations, view.level, view.station]);

  const projectGraph = useMemo(
    () =>
      view.level === "station"
        ? { nodes: [], edges: [], expandedRelations: [] as string[] }
        : computeProjectGraph(
            {
              project,
              baseProject,
              view,
              proposal,
              scan,
              replayMeta,
              objectStates,
              diagnostics,
              onView,
              onEnter,
              onStep,
              onOpenStep,
              onSelectStation,
              onSelectLink,
              onTuneFlowNode,
              onInsertStepAfter,
              branchFilter,
              onConnect,
              onLocate,
              stationIoStats,
              onGoBinding,
            },
            selectedStation,
            selectedPort,
            compatibleHandles,
            Boolean(connectingFrom),
            handleSelectStation,
            handleSelectLink,
            showHostEdges,
          ),
    [
      project,
      baseProject,
      view,
      proposal,
      scan,
      replayMeta,
      objectStates,
      diagnostics,
      onView,
      onEnter,
      onStep,
      onOpenStep,
      onSelectStation,
      onSelectLink,
      onTuneFlowNode,
      onInsertStepAfter,
      branchFilter,
      onConnect,
      onLocate,
      stationIoStats,
      onGoBinding,
      selectedStation,
      selectedPort,
      compatibleHandles,
      connectingFrom,
      handleSelectStation,
      handleSelectLink,
      showHostEdges,
    ],
  );

  const stepGraph = useMemo(
    () =>
      view.level === "station"
        ? computeStepGraph(
            {
              project,
              baseProject,
              view,
              proposal,
              scan,
              replayMeta,
              objectStates,
              diagnostics,
              onView,
              onEnter,
              onStep,
              onOpenStep,
              onSelectStation,
              onSelectLink,
              onTuneFlowNode,
              onInsertStepAfter,
              branchFilter,
              onConnect,
              onLocate,
              stationIoStats,
              onGoBinding,
            },
            Boolean(connectingFrom),
            expandedFlowNodes,
            setExpandedFlowNode,
          )
        : { nodes: [], edges: [], station: null },
    [
      project,
      baseProject,
      view,
      proposal,
      scan,
      replayMeta,
      objectStates,
      diagnostics,
      onView,
      onEnter,
      onStep,
      onOpenStep,
      onSelectStation,
      onSelectLink,
      onTuneFlowNode,
      onInsertStepAfter,
      branchFilter,
      onConnect,
      onLocate,
      stationIoStats,
      onGoBinding,
      connectingFrom,
      expandedFlowNodes,
      setExpandedFlowNode,
    ],
  );

  const activeGraph = view.level === "station" ? stepGraph : projectGraph;
  const [nodes, setNodes, onNodesChange] = useNodesState(activeGraph.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(activeGraph.edges);

  useEffect(() => {
    setNodes((prev) => {
      if (draggingNodeIdsRef.current.size === 0) return activeGraph.nodes;
      const prevById = new Map(prev.map((n) => [n.id, n]));
      return activeGraph.nodes.map((n) => {
        if (!draggingNodeIdsRef.current.has(n.id)) return n;
        const current = prevById.get(n.id);
        return current ? { ...n, position: current.position, dragging: true } : n;
      });
    });
    setEdges(activeGraph.edges);
  }, [activeGraph.nodes, activeGraph.edges, setNodes, setEdges]);

  // Viewport restoration when switching levels / stations
  const viewKey = `${view.level || "project"}:${view.station || ""}`;

  /**
   * 打开或复位当前这张图。项目总图整体适配；工站步序图整体放得下才整体适配，
   * 放不下就保持可读缩放并对齐到入口步（或选中的步），其余靠滚动浏览。
   */
  const focusGraph = useCallback(
    async (duration: number, isCancelled?: () => boolean) => {
      const cancelled = isCancelled ?? (() => false);
      const frame = await waitForCanvasLayout(reactFlow, canvasRef.current, cancelled);
      if (cancelled() || !frame || frame.width === 0 || frame.height === 0) return;
      const bounds = reactFlow.getNodesBounds(reactFlow.getNodes());
      const stationLevel = view.level === "station";
      const fitted = fittedViewport(bounds, frame, stationLevel);
      if (!stationLevel) {
        await reactFlow.setViewport(fitted, { duration });
        return;
      }
      const focusStep = view.selected_step !== undefined ? reactFlow.getNode(`step:${view.selected_step}`) : undefined;
      const measured = focusStep?.measured;
      const focus =
        focusStep && measured?.width && measured.height
          ? { x: focusStep.position.x, y: focusStep.position.y, width: measured.width, height: measured.height }
          : null;
      const next = readableViewport({
        frame: { width: frame.width, height: frame.height },
        bounds,
        zoom: fitted.zoom,
        focus,
      });
      await reactFlow.setViewport(next ?? fitted, { duration });
    },
    [reactFlow, view.level, view.selected_step],
  );
  const focusGraphRef = useRef(focusGraph);
  useEffect(() => {
    focusGraphRef.current = focusGraph;
  }, [focusGraph]);

  useEffect(() => {
    if (lastViewKeyRef.current === viewKey) return;
    let cancelled = false;
    const savedViewport = view.viewport;
    const cancel = nextFrame(() => {
      // 到这里才记「已处理」：开发模式的 StrictMode 会把挂载时的副作用清掉再跑一遍，提前记会让恢复被跳过。
      lastViewKeyRef.current = viewKey;
      void (async () => {
        // 这里的视口修正一律不做动画：动画帧被节流时过渡不会推进，修正就落不了地。
        if (!savedViewport) {
          await focusGraphRef.current(0, () => cancelled);
          return;
        }
        await reactFlow.setViewport(savedViewport, { duration: 0 });
        if (view.level === "station") {
          // 旧版本把几十步的步序图整体适配到 20%，节点小得看不清：这样的缩放不再沿用。
          if (savedViewport.zoom < UNREADABLE_BELOW) await focusGraphRef.current(0, () => cancelled);
          return;
        }
        // 保存的视口是按当时的画布大小记下来的；窗口变矮或节点变高之后，工站节点会被顶出画布，
        // 标题和「进入步序」一起被裁掉，用户就进不了工站。露不全就改为整体适配。
        await waitForCanvasLayout(reactFlow, canvasRef.current, () => cancelled);
        if (!cancelled && !stationNodesFullyVisible(canvasRef.current)) {
          await focusGraphRef.current(0, () => cancelled);
        }
      })();
    });
    // 依赖里故意不放 view.viewport / focusGraph：恢复视口本身会触发 onMoveEnd 写回 view，
    // 那次重跑不能把还在进行的「工站是否露全」检查取消掉。只在换图或卸载时取消。
    return () => {
      cancelled = true;
      cancel();
    };
  }, [viewKey, reactFlow]);

  // Toolbar「适配视图」trigger
  const lastFitRef = useRef<number | undefined>(fitSignal);
  useEffect(() => {
    if (fitSignal === undefined || fitSignal === lastFitRef.current) return;
    lastFitRef.current = fitSignal;
    nextFrame(() => {
      void focusGraph(200);
    });
  }, [fitSignal, focusGraph]);

  // 画布尺寸变化后的校正：立即到位，不做动画（布局校正期间动画帧不一定在跑）
  const lastRefitRef = useRef<number | undefined>(refitSignal);
  useEffect(() => {
    if (refitSignal === undefined || refitSignal === lastRefitRef.current) return;
    lastRefitRef.current = refitSignal;
    nextFrame(() => {
      void focusGraph(0);
    });
  }, [refitSignal, focusGraph]);

  // Explicit relayout trigger
  useEffect(() => {
    if (relayoutSignal === undefined || relayoutSignal === lastRelayoutRef.current) return;
    lastRelayoutRef.current = relayoutSignal;
    onView((prev) => {
      const nextPositions: Record<string, { x: number; y: number }> = { ...(prev.positions || {}) };
      if (prev.level === "station" && prev.station) {
        for (const key of Object.keys(nextPositions)) {
          if (key.startsWith(`${prev.station}:`)) delete nextPositions[key];
        }
      } else {
        activeGraph.nodes.forEach((node, idx) => {
          nextPositions[node.id] = { x: 90 + (idx % 4) * 340, y: 70 + Math.floor(idx / 4) * 270 };
        });
      }
      return { ...prev, positions: nextPositions, viewport: undefined };
    });
    nextFrame(() => {
      void focusGraph(200);
    });
  }, [relayoutSignal, activeGraph.nodes, onView, focusGraph]);

  const handleConnectStart = useCallback((_: MouseEvent | TouchEvent, params: OnConnectStartParams) => {
    setConnectingFrom(params);
    setConnectError(null);
  }, []);

  const handleConnectEnd = useCallback(
    (event: MouseEvent | TouchEvent, connectionState: FinalConnectionState) => {
      const startParams = connectingFrom;
      setConnectingFrom(null);
      if (connectionState.isValid) return;

      const clientX = "clientX" in event ? event.clientX : event.changedTouches?.[0]?.clientX ?? 0;
      const clientY = "clientY" in event ? event.clientY : event.changedTouches?.[0]?.clientY ?? 0;
      const rect = canvasRef.current?.getBoundingClientRect();

      let targetNodeId = connectionState.toNode?.id;
      let targetHandleId = connectionState.toHandle?.id ?? null;

      if ((!targetNodeId || !targetHandleId) && typeof document !== "undefined") {
        const hit = document.elementFromPoint(clientX, clientY)?.closest(".react-flow__handle");
        if (hit) {
          targetHandleId = hit.getAttribute("data-handleid") || targetHandleId;
          targetNodeId = hit.getAttribute("data-nodeid") || hit.closest(".react-flow__node")?.getAttribute("data-id") || targetNodeId;
        }
      }

      if (!targetNodeId || !startParams?.nodeId) return;

      const check = validateConnection({
        source: startParams.nodeId,
        target: targetNodeId,
        sourceHandle: startParams.handleId ?? null,
        targetHandle: targetHandleId,
      });

      if (
        !check.valid &&
        (check.code === "occupied" || check.code === "needs_port") &&
        view.level !== "station" &&
        startParams.nodeId.startsWith("station:") &&
        targetNodeId.startsWith("station:") &&
        startParams.nodeId !== targetNodeId
      ) {
        const srcName = startParams.nodeId.replace("station:", "");
        const tgtName = targetNodeId.replace("station:", "");
        const srcStation = project.stations.find((s) => s.station === srcName);
        const tgtStation = project.stations.find((s) => s.station === tgtName);
        const rawSrcPort = startParams.handleId || "";
        const rawTgtPort = targetHandleId || "";
        const existingSrcPort = srcStation?.ports[rawSrcPort];
        const existingTgtPort = tgtStation?.ports[rawTgtPort];
        const needCreateSourcePort = !existingSrcPort || existingSrcPort.direction !== "out";
        const tgtOccupied =
          Boolean(existingTgtPort && existingTgtPort.direction === "in") &&
          isTargetPortOccupied(project, tgtName, rawTgtPort);
        const needCreateTargetPort =
          !existingTgtPort || existingTgtPort.direction !== "in" || tgtOccupied;
        const sourcePort = needCreateSourcePort
          ? suggestFreePortName(srcStation, `Out_${tgtName}`)
          : rawSrcPort;
        const targetPort = needCreateTargetPort
          ? suggestFreePortName(tgtStation, `In_${srcName}`)
          : rawTgtPort;
        setPendingStationConnect({
          sourceStation: srcName,
          targetStation: tgtName,
          sourcePort,
          needCreateSourcePort,
          targetPort,
          needCreateTargetPort,
          portType: existingSrcPort?.type || existingTgtPort?.type || "Bool",
          role: "data",
          relation: "工站协作",
          reasonText: check.reason || "将创建端口并建立连线",
        });
        return;
      }

      if (!check.valid && check.reason) {
        const x = rect ? Math.min(rect.width - 260, Math.max(12, clientX - rect.left + 10)) : 24;
        const y = rect ? Math.min(rect.height - 64, Math.max(12, clientY - rect.top - 18)) : 24;
        setConnectError({ message: check.reason, x, y });
      }
    },
    [connectingFrom, project, validateConnection, view.level],
  );

  useEffect(() => {
    if (!connectError) return;
    const t = window.setTimeout(() => setConnectError(null), 4200);
    return () => window.clearTimeout(t);
  }, [connectError]);

  const handleEdgeClick = useCallback(
    (_: React.MouseEvent, edge: Edge) => {
      const data = edge.data as { kind?: string; relation?: string; linkId?: string } | undefined;
      if (data?.kind === "bundle" && data.relation) {
        const rel = data.relation;
        onView((prev) => ({
          ...prev,
          expanded_relations: Array.from(new Set([...(prev.expanded_relations || []), rel])),
          selected_link: data.linkId,
        }));
        if (data.linkId && onSelectLink) onSelectLink(data.linkId);
      } else if (data?.kind === "link" && data.linkId) {
        handleSelectLink(data.linkId);
      }
    },
    [onView, onSelectLink, handleSelectLink],
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "Enter") {
        if (view.level !== "station" && selectedStation) {
          e.preventDefault();
          onEnter(selectedStation);
        } else if (view.level === "station" && view.selected_step !== undefined) {
          e.preventDefault();
          onStep(view.selected_step);
        }
      } else if ((e.key === "Escape" || e.key === "Backspace") && view.level === "station") {
        e.preventDefault();
        onView((prev) => ({ ...prev, level: "project", station: undefined, selected_step: undefined }));
      }
    },
    [view.level, view.selected_step, selectedStation, onEnter, onStep, onView],
  );

  const currentStationGuards = stepGraph.station?.guards || [];
  const expandedRelations = view.expanded_relations || [];
  const collapsedSet = new Set(view.collapsed || []);
  const expandedRegions = Array.from(
    new Set(
      project.stations
        .map((s) => s.region)
        .filter((r): r is string => Boolean(r) && !collapsedSet.has(r!)),
    ),
  );

  return (
    <div
      ref={canvasRef}
      className="bp-canvas"
      tabIndex={0}
      aria-label={view.level === "station" ? "工站执行图" : "项目总图"}
      onKeyDown={handleKeyDown}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        defaultViewport={view.viewport || { x: 0, y: 0, zoom: 1 }}
        minZoom={CANVAS_MIN_ZOOM}
        maxZoom={CANVAS_MAX_ZOOM}
        // 滚轮不再缩放：在画布上滚动页面会把图缩成一团、把工站节点推出视野。
        // 工站里的步序图很长，滚轮用来上下浏览；缩放统一走 Ctrl/⌘ + 滚轮和左下角的按钮。
        zoomOnScroll={false}
        panOnScroll={view.level === "station"}
        isValidConnection={conn => validateConnection(conn as Connection).valid}
        onConnectStart={handleConnectStart}
        onConnectEnd={handleConnectEnd}
        onConnect={conn => {
          const check = validateConnection(conn);
          if (!check.valid) return;
          if (view.level === "station" && conn.sourceHandle === "branch" && view.station) {
            const fromStep = Number((conn.source || "").replace("step:", ""));
            const toStep = Number((conn.target || "").replace("step:", ""));
            setPendingBranchConnect({
              stationId: view.station,
              fromStep,
              toStep,
              condition: "",
            });
            return;
          }
          onConnect(conn);
        }}
        onEdgeClick={handleEdgeClick}
        onPaneClick={() => {
          setConnectError(null);
          if (view.level !== "station" && selectedStation) {
            setLocalSelectedStation(undefined);
            setLocalSelectedPort(undefined);
            if (onSelectStation) onSelectStation("");
            else onView((prev) => ({ ...prev, selected_station: undefined, selected_port: undefined, selected_link: undefined }));
          }
        }}
        onNodeDragStart={(_, node) => {
          draggingNodeIdsRef.current.add(node.id);
        }}
        onNodeDragStop={(_, node) => {
          draggingNodeIdsRef.current.delete(node.id);
          onView((prev) => {
            const key = prev.level === "station" ? `${prev.station}:${node.id}` : node.id;
            return { ...prev, positions: { ...(prev.positions || {}), [key]: node.position } };
          });
        }}
        onMoveEnd={(_, viewport) => onView((prev) => ({ ...prev, viewport }))}
      >
        <Background color="#d5dcd0" gap={24} size={1} />
        {/* 自带的「适配」按钮走 fitView()，会按没量完的节点范围去适配；适配统一由工具栏的「适配视图」负责。 */}
        <Controls showInteractive={false} showFitView={false} />

        {view.level === "station" && currentStationGuards.length > 0 && (
          <Panel position="top-left" className="bp-guards-banner">
            <button
              type="button"
              className="bp-chip-btn"
              aria-expanded={guardsOpen}
              onClick={() => setGuardsOpen((v) => !v)}
            >
              🛡 常驻安全监视 ({currentStationGuards.length}) {guardsOpen ? "▴" : "▾"}
            </button>
            {guardsOpen && (
              <>
                <small style={{ display: "block", marginTop: 4 }}>
                  生效范围：全程监视（故障步 / no_guard 除外）
                </small>
                <ul>
                  {currentStationGuards.map((g, idx) => (
                    <li key={idx} title={g.if}>
                      <span>
                        {stepGraph.station ? readable(stepGraph.station, g.if) : g.if}
                      </span>{" "}
                      →{" "}
                      {g.goto != null
                        ? `跳至步 ${g.goto}`
                        : g.call
                          ? `调用 ${g.call}`
                          : g.alarm
                            ? `报警 ${g.alarm.component}.${g.alarm.problem}`
                            : "执行动作"}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </Panel>
        )}

        {view.level !== "station" && (
          <Panel position="top-right">
            <button
              type="button"
              className={`bp-chip-btn${showHostEdges ? " is-active" : ""}`}
              onClick={() => setShowHostEdges((v) => !v)}
              title="切换总图上 Host 主控状态引用虚线的显示"
            >
              {showHostEdges ? "隐藏 Host 连线" : "显示 Host 连线"}
            </button>
          </Panel>
        )}

        {view.level !== "station" && (expandedRelations.length > 0 || expandedRegions.length > 0) && (
          <Panel position="top-left" className="bp-expanded-bar">
            {expandedRegions.length > 0 && (
              <>
                <span>已展开区域：</span>
                {expandedRegions.map((reg) => (
                  <button
                    key={`reg:${reg}`}
                    type="button"
                    aria-label={`收起区域 ${reg}`}
                    onClick={() =>
                      onView((prev) => ({
                        ...prev,
                        collapsed: Array.from(new Set([...(prev.collapsed || []), reg])),
                      }))
                    }
                  >
                    {reg} · 收起 ×
                  </button>
                ))}
              </>
            )}
            {expandedRelations.length > 0 && (
              <>
                <span>已展开业务关系：</span>
                {expandedRelations.map(rel => (
                  <button
                    key={rel}
                    type="button"
                    onClick={() =>
                      onView((prev) => ({
                        ...prev,
                        expanded_relations: (prev.expanded_relations || []).filter(item => item !== rel),
                      }))
                    }
                  >
                    {rel} · 收起 ×
                  </button>
                ))}
              </>
            )}
          </Panel>
        )}

        {scan && (
          <Panel position="top-right" className={replayMeta?.live ? "bp-replay-banner bp-replay-banner--live" : "bp-replay-banner"}>
            {replayMeta?.live ? (
              <>
                <strong>实时状态</strong>
                <span>{replayMeta.scenarioName || "OPC UA 在线监控（只读）"}</span>
                <code>刷新 #{scan.scan + 1}</code>
              </>
            ) : (
              <>
                <strong>回放证据</strong>
                <span>{replayMeta?.scenarioName || "当前回放场景"}</span>
                <code>扫描 #{(replayMeta?.scanIndex ?? scan.scan) + 1}</code>
              </>
            )}
          </Panel>
        )}
      </ReactFlow>

      {connectError && (
        <div
          role="alert"
          className="bp-connect-popover"
          style={{ left: `${connectError.x}px`, top: `${connectError.y}px` }}
        >
          <strong>连接不可用</strong>
          <span>{connectError.message}</span>
          <button type="button" onClick={() => setConnectError(null)}>×</button>
        </div>
      )}

      {pendingStationConnect && (
        <div
          role="dialog"
          aria-label="创建端口并建立站间连接"
          className="bp-connect-popover"
          style={{ left: "24px", top: "24px", maxWidth: 360, display: "grid", gap: 6 }}
        >
          <strong>批量建端口并连线（{pendingStationConnect.sourceStation} → {pendingStationConnect.targetStation}）</strong>
          <small className="bp-muted">{pendingStationConnect.reasonText}</small>
          <label className="bp-inline-row" style={{ gap: 6 }}>
            <span>源端口 (out)</span>
            <input
              type="text"
              aria-label="源端口名称"
              value={pendingStationConnect.sourcePort}
              disabled={!pendingStationConnect.needCreateSourcePort}
              onChange={(e) =>
                setPendingStationConnect((prev) => (prev ? { ...prev, sourcePort: e.target.value } : prev))
              }
            />
          </label>
          <label className="bp-inline-row" style={{ gap: 6 }}>
            <span>目标端口 (in)</span>
            <input
              type="text"
              aria-label="目标端口名称"
              value={pendingStationConnect.targetPort}
              disabled={!pendingStationConnect.needCreateTargetPort}
              onChange={(e) =>
                setPendingStationConnect((prev) => (prev ? { ...prev, targetPort: e.target.value } : prev))
              }
            />
          </label>
          <label className="bp-inline-row" style={{ gap: 6 }}>
            <span>连接角色</span>
            <select
              aria-label="连接角色"
              value={pendingStationConnect.role}
              onChange={(e) =>
                setPendingStationConnect((prev) =>
                  prev ? { ...prev, role: e.target.value as "data" | "request" | "ack" } : prev,
                )
              }
            >
              <option value="data">data · 数据</option>
              <option value="request">request · 请求</option>
              <option value="ack">ack · 回执</option>
            </select>
          </label>
          <label className="bp-inline-row" style={{ gap: 6 }}>
            <span>关系语义</span>
            <input
              type="text"
              aria-label="关系语义"
              value={pendingStationConnect.relation}
              onChange={(e) =>
                setPendingStationConnect((prev) => (prev ? { ...prev, relation: e.target.value } : prev))
              }
            />
          </label>
          <div className="bp-inline-row" style={{ justifyContent: "flex-end", gap: 6 }}>
            <button type="button" onClick={() => setPendingStationConnect(null)}>
              取消
            </button>
            <button
              type="button"
              className="bp-primary"
              disabled={
                !pendingStationConnect.sourcePort.trim() || !pendingStationConnect.targetPort.trim()
              }
              onClick={() => {
                const cur = pendingStationConnect;
                const op = planStationBatchConnectionOp({
                  project,
                  sourceStation: cur.sourceStation,
                  sourcePort: cur.sourcePort.trim(),
                  needCreateSourcePort: cur.needCreateSourcePort,
                  targetStation: cur.targetStation,
                  targetPort: cur.targetPort.trim(),
                  needCreateTargetPort: cur.needCreateTargetPort,
                  portType: cur.portType,
                  role: cur.role,
                  relation: cur.relation,
                });
                if (onPropose) {
                  onPropose(op);
                } else if (op.kind === "link") {
                  onConnect({
                    source: `station:${cur.sourceStation}`,
                    target: `station:${cur.targetStation}`,
                    sourceHandle: cur.sourcePort.trim(),
                    targetHandle: cur.targetPort.trim(),
                  });
                } else {
                  setConnectError({ message: "当前容器未挂载提案通道，无法提交批量端口变更", x: 24, y: 24 });
                }
                setPendingStationConnect(null);
              }}
            >
              确认生成连接草案
            </button>
          </div>
        </div>
      )}

      {pendingBranchConnect && (
        <div
          role="dialog"
          aria-label="添加条件分支连线"
          className="bp-connect-popover"
          style={{ left: "24px", top: "24px", maxWidth: 340, display: "grid", gap: 6 }}
        >
          <strong>
            添加优先分支（步 {pendingBranchConnect.fromStep} → 步 {pendingBranchConnect.toStep}）
          </strong>
          <label className="bp-inline-row" style={{ gap: 6 }}>
            <span>触发条件</span>
            <input
              type="text"
              aria-label="分支触发条件"
              placeholder="例如：Host.Cancel OR Part.NG"
              value={pendingBranchConnect.condition}
              onChange={(e) =>
                setPendingBranchConnect((prev) => (prev ? { ...prev, condition: e.target.value } : prev))
              }
            />
          </label>
          <div className="bp-inline-row" style={{ justifyContent: "flex-end", gap: 6 }}>
            <button type="button" onClick={() => setPendingBranchConnect(null)}>
              取消
            </button>
            <button
              type="button"
              className="bp-primary"
              disabled={!pendingBranchConnect.condition.trim()}
              onClick={() => {
                const cur = pendingBranchConnect;
                const st = project.stations.find((s) => s.station === cur.stationId);
                if (st && onPropose) {
                  onPropose(buildSfcBranchEditOp(st, cur.fromStep, cur.toStep, cur.condition));
                } else if (!onPropose) {
                  setConnectError({ message: "当前容器未挂载提案通道，无法写入条件分支", x: 24, y: 24 });
                }
                setPendingBranchConnect(null);
              }}
            >
              确认添加分支
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export const BlueprintCanvas = memo(function BlueprintCanvas(props: BlueprintCanvasProps) {
  return (
    <ReactFlowProvider>
      <BlueprintCanvasInner {...props} />
    </ReactFlowProvider>
  );
});
