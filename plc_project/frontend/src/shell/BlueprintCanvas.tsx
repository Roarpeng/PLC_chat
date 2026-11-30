import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type FinalConnectionState,
  type Node,
  type NodeProps,
  type OnConnectStartParams,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type {
  BlueprintDiagnostic,
  BlueprintProject,
  BlueprintProposal,
  BlueprintStation,
  BlueprintView,
  CellReplay,
  ImportedObjectState,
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
  replayMeta?: { scenarioName?: string; scanIndex?: number } | null;
  objectStates?: ImportedObjectState[];
  diagnostics?: BlueprintDiagnostic[];
  onView: (view: BlueprintView) => void;
  onEnter: (station: string) => void;
  onStep: (step: number) => void;
  onSelectStation?: (station: string, port?: string) => void;
  onSelectLink?: (linkId: string) => void;
  onConnect: (connection: Connection) => void;
  onLocate: (reference: string) => void;
  relayoutSignal?: number;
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
  onSelect: (station: string, port?: string) => void;
  onEnter: (station: string) => void;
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
  highlighted: boolean;
  isDimmed: boolean;
  onLocate: (reference: string) => void;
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

type StepNodeData = {
  station: string;
  step: StationStep;
  active: boolean;
  selected: boolean;
  diff?: DiffKind;
  diffNotes: string[];
  observed?: boolean | null;
  condition?: ScanStationState["condition"];
  refs: { ref: string; count: number }[];
  diagnostics: BlueprintDiagnostic[];
  connectingActive: boolean;
  compatibleIn: boolean;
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

function StationNode({ data }: NodeProps) {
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
    onSelect,
    onEnter,
    onLocate,
  } = data as unknown as StationNodeData;

  const entries = Object.entries(station.ports || {});
  const inPorts = entries.filter(([, p]) => p.direction === "in");
  const outPorts = entries.filter(([, p]) => p.direction === "out");
  const isFault = scanState?.state === "fault";
  const isBlocked = scanState?.condition?.observed === false || scanState?.condition?.observed === null;

  const renderPortRow = ([name, port]: [string, StationPort]) => {
    const cat = inferPortCategory(name, port);
    const handleKey = `station:${station.station}:${name}`;
    const isCompat = compatibleHandles ? compatibleHandles.has(handleKey) : false;
    const isPortSelected = selected && selectedPort === name;
    return (
      <div
        key={name}
        role="button"
        tabIndex={0}
        className={`bp-node__port bp-node__port--${port.direction}${isPortSelected ? " bp-node__port--selected" : ""}${connectingActive && isCompat ? " bp-node__port--compat" : ""}${connectingActive && !isCompat ? " bp-node__port--incompat" : ""}`}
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

      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>{station.station} · 执行工站{station.region ? ` · ${station.region}` : ""}</small>
          <strong>{station.name}</strong>
        </div>
        {diff !== "removed" && (
          <button
            type="button"
            className="bp-node__enter-btn"
            title="双击或点击进入工站步序"
            onClick={e => {
              e.stopPropagation();
              onEnter(station.station);
            }}
          >
            进入步序 →
          </button>
        )}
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

      {entries.length > 0 ? (
        <div className="bp-node__ports">
          {inPorts.length > 0 && (
            <div className="bp-port-group">
              <div className="bp-port-group__title">输入端口 ({inPorts.length})</div>
              {inPorts.map(renderPortRow)}
            </div>
          )}
          {outPorts.length > 0 && (
            <div className="bp-port-group">
              <div className="bp-port-group__title">输出端口 ({outPorts.length})</div>
              {outPorts.map(renderPortRow)}
            </div>
          )}
        </div>
      ) : (
        <small className="bp-node__hint">单击选中 · 双击或点击「进入步序」查看扫描逻辑</small>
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
        <code>{members.map(m => m.station).join(" · ")}</code>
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
              <strong>⚠ {alert.station} 步 {alert.step} 阻塞</strong>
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

function InterfaceNode({ data }: NodeProps) {
  const { number, title, signals, highlighted, isDimmed, onLocate } = data as unknown as InterfaceNodeData;
  return (
    <div
      className={[
        "bp-node bp-node--interface",
        highlighted ? "bp-node--neighbor" : "",
        isDimmed ? "bp-node--dimmed" : "",
      ].filter(Boolean).join(" ")}
      title="外部接口/物理工位（无独立步序），双击查看关联工站与信号"
      onClick={e => {
        e.stopPropagation();
        onLocate(`Interface.${number}`);
      }}
      onDoubleClick={e => {
        e.stopPropagation();
        onLocate(`Interface:${number}`);
      }}
    >
      <Handle id="target" type="target" position={Position.Left} style={{ top: "24px" }} />
      <Handle id="source" type="source" position={Position.Right} style={{ top: "24px" }} />
      <div className="bp-node__header">
        <div className="bp-node__title-block">
          <small>外部接口 · 位置 {number}</small>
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
      <small className="bp-node__hint">物理工位 / 外部接口（无独立步序）· 双击定位关联工站</small>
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
  const { station, seqName, startStep, stepCount, callers, hasReturn, active, blocked, diff, onExpand } =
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
          <small>{station} · 子流程（已折叠）</small>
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

function StepNode({ data }: NodeProps) {
  const {
    step,
    active,
    selected,
    diff,
    diffNotes,
    observed,
    condition,
    refs,
    diagnostics,
    connectingActive,
    compatibleIn,
    onStep,
    onLocate,
  } = data as unknown as StepNodeData;

  const doSummary = summarizeStatements(step.do);
  const thenSummary = summarizeStatements(step.then);
  const isBlocked = active && (observed === false || observed === null);

  return (
    <div
      className={[
        "bp-node bp-node--step",
        active ? "bp-node--active" : "",
        selected ? "bp-node--selected" : "",
        isBlocked ? "bp-node--fault" : "",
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
            {step.call && <span className="bp-badge bp-badge--call">调用 {step.call}</span>}
            {step.return && <span className="bp-badge bp-badge--return">返回</span>}
            {step.timeout_ms !== undefined && (
              <span className="bp-badge bp-badge--timeout">
                超时 {step.timeout_ms}ms{step.on_timeout?.goto !== undefined ? ` → ${step.on_timeout.goto}` : ""}
              </span>
            )}
            {step.no_guard && <span className="bp-badge">no_guard</span>}
          </div>
        </div>
        <strong>{step.name}</strong>
      </div>

      {diff && (
        <div className={`bp-diff-badge bp-diff-badge--${diff}`}>
          {diff === "added" ? "＋ 新增步骤" : diff === "removed" ? "－ 将删除" : "✎ 提案修改"}
          {diffNotes.map((note, idx) => (
            <div key={idx} className="bp-diff-badge__line">{note}</div>
          ))}
        </div>
      )}

      {doSummary && (
        <p>
          <b>进入时执行</b> {doSummary}
        </p>
      )}

      {(step.wait || step.after || step.stable_ms > 0) && (
        <p className={isBlocked ? "bp-node__blocked" : ""}>
          <b>每扫检查</b> {step.wait || "保持计时"}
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
            <div key={idx} className="bp-step__when-item">
              <span>{idx + 1} · {handler.if}</span>
              <code>
                {handler.goto !== undefined
                  ? `→ 步 ${handler.goto}`
                  : handler.call
                    ? `→ 调用 ${handler.call}`
                    : handler.return !== undefined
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
        <p>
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

      <Handle id="next" type="source" position={Position.Bottom} />
      <Handle id="branch" type="source" position={Position.Right} style={{ top: "48%" }} />
      <Handle id="call" type="source" position={Position.Right} style={{ top: "75%" }} />
      <Handle id="timeout" type="source" position={Position.Left} style={{ top: "75%" }} />
    </div>
  );
}

const nodeTypes = {
  station: StationNode,
  region: RegionNode,
  interface: InterfaceNode,
  host: HostNode,
  imported: ImportedNode,
  subflow: SubflowNode,
  step: StepNode,
};

function computeProjectGraph(
  props: BlueprintCanvasProps,
  selectedStation: string | undefined,
  selectedPort: string | undefined,
  compatibleHandles: Set<string> | null,
  connectingActive: boolean,
  onSelectStationInternal: (station: string, port?: string) => void,
  onSelectLinkInternal: (linkId: string) => void,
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
      if (stScan && (stScan.state === "fault" || stScan.condition?.observed === false || stScan.condition?.observed === null)) {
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
        onExpand: () => props.onView({ ...view, collapsed: (view.collapsed || []).filter(item => item !== region) }),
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
        onSelect: onSelectStationInternal,
        onEnter: props.onEnter,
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
        highlighted: neighborNodeIds.has(id),
        isDimmed: hasSelection && !neighborNodeIds.has(id),
        onLocate: props.onLocate,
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
    } else if (reference.startsWith("Host.") && nodes.some(n => n.id === "host:main")) {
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

  const visibleSteps = station.steps.filter(step => !hiddenToSubflow.has(step.step));
  const removedGhostSteps = baseStation
    ? baseStation.steps.filter(s => removedSteps.has(s.step) && !hiddenToSubflow.has(s.step))
    : [];

  const occupied: { x: number; y: number; w: number; h: number }[] = [];
  for (const [key, pos] of Object.entries(view.positions || {})) {
    if (key.startsWith(`${station.station}:`)) occupied.push({ x: pos.x, y: pos.y, w: 270, h: 220 });
  }
  const registerBox = (pos: { x: number; y: number }) => {
    occupied.push({ x: pos.x, y: pos.y, w: 270, h: 220 });
    return pos;
  };

  const scanStation = scan?.stations[station.station];
  const nodes: Node[] = [];

  // SubflowNodes
  let subIdx = 0;
  for (const [subflowId, info] of subflowInfo) {
    const posKey = `${station.station}:${subflowId}`;
    const preferred = { x: 80 + (subIdx % 4) * 320, y: 70 + Math.floor(subIdx / 4) * 240 };
    const pos = view.positions?.[posKey] || registerBox(findNonOverlappingPos(preferred, occupied));
    subIdx += 1;
    const activeInSubflow = info.steps.some(s => scanStation?.step === s.step);
    const blockedInSubflow = activeInSubflow && (scanStation?.state === "fault" || scanStation?.condition?.observed === false || scanStation?.condition?.observed === null);
    const hasDiff = info.steps.some(s => addedSteps.has(s.step) || modifiedStepNotes.has(s.step));
    nodes.push({
      id: subflowId,
      type: "subflow",
      position: pos,
      data: {
        station: station.station,
        seqName: info.seqName,
        startStep: info.startStep,
        stepCount: info.steps.length,
        callers: info.callers,
        hasReturn: info.hasReturn,
        active: activeInSubflow,
        blocked: blockedInSubflow,
        diff: hasDiff ? "modified" : undefined,
        onExpand: () =>
          props.onView({
            ...view,
            collapsed: (view.collapsed || []).filter(c => c !== `${station.station}:${info.seqName}`),
          }),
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

  allStepsToRender.forEach(({ step, diff }, index) => {
    const id = `step:${step.step}`;
    const posKey = `${station.station}:${id}`;
    const preferred = { x: 80 + ((index + subIdx) % 4) * 320, y: 70 + Math.floor((index + subIdx) / 4) * 260 };
    const pos = view.positions?.[posKey] || registerBox(findNonOverlappingPos(preferred, occupied));
    const refs = extractStepRefs(step).map(ref => ({ ref, count: refCountInProject(project, ref) }));
    const isActive = scanStation?.step === step.step;
    nodes.push({
      id,
      type: "step",
      position: pos,
      data: {
        station: station.station,
        step,
        active: isActive,
        selected: view.selected_step === step.step,
        diff,
        diffNotes: modifiedStepNotes.get(step.step) || [],
        observed: isActive ? scanStation?.condition?.observed : undefined,
        condition: isActive ? scanStation?.condition : undefined,
        refs,
        diagnostics: diagnostics.filter(d => d.station === station.station && d.step === step.step),
        connectingActive,
        compatibleIn: connectingActive && diff !== "removed",
        onStep: props.onStep,
        onLocate: props.onLocate,
      } satisfies StepNodeData,
    });
  });

  // Step & Subflow Edge Routing
  const visibleNodeIds = new Set(nodes.map(n => n.id));
  const resolveNodeId = (stepNum: number | undefined): string | null => {
    if (stepNum === undefined) return null;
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
          : COLORS[kind];
    edges.push({
      id,
      source,
      target,
      sourceHandle,
      targetHandle: "in",
      label,
      animated: diff === "added" || diff === "modified",
      markerEnd: { type: MarkerType.ArrowClosed, color: stroke },
      style: {
        stroke,
        strokeWidth: kind === "sequence" ? 2 : 1.6,
        strokeDasharray: diff === "removed" || kind === "branch" || kind === "timeout" ? "5 4" : undefined,
      },
      labelStyle: { fill: stroke, fontSize: 10 },
    });
  };

  for (const step of station.steps) {
    const src = resolveNodeId(step.step);
    const prev = baseStepByNum.get(step.step);

    if (step.next !== undefined) {
      const nextDiff: DiffKind | undefined = proposal && baseStation
        ? !prev
          ? "added"
          : prev.next !== step.next
            ? "modified"
            : undefined
        : undefined;
      pushEdge(
        `next:${step.step}`,
        src,
        resolveNodeId(step.next),
        "next",
        step.wait ? `满足 ${step.wait}` : "顺序",
        "sequence",
        nextDiff,
      );
    }
    if (prev?.next !== undefined && prev.next !== step.next && proposal && baseStation) {
      pushEdge(`removed-next:${step.step}`, src, resolveNodeId(prev.next), "next", `原顺序 → ${prev.next}`, "sequence", "removed");
    }

    if (step.call && station.sequences[step.call] !== undefined) {
      const subId = `subflow:${station.station}:${step.call}`;
      const callTarget = visibleNodeIds.has(subId) ? subId : resolveNodeId(station.sequences[step.call]);
      pushEdge(`call:${step.step}`, src, callTarget, "call", `调用 ${step.call}`, "call");
    }

    step.when.forEach((handler, idx) => {
      if (handler.goto !== undefined) {
        pushEdge(
          `branch:${step.step}:${idx}`,
          src,
          resolveNodeId(handler.goto),
          "branch",
          `${idx + 1} · ${handler.if}`,
          "branch",
        );
      } else if (handler.call && station.sequences[handler.call] !== undefined) {
        const subId = `subflow:${station.station}:${handler.call}`;
        const callTarget = visibleNodeIds.has(subId) ? subId : resolveNodeId(station.sequences[handler.call]);
        pushEdge(`branch-call:${step.step}:${idx}`, src, callTarget, "branch", `${idx + 1} · 调用 ${handler.call}`, "call");
      }
    });

    if (step.timeout_ms !== undefined && step.on_timeout?.goto !== undefined) {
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

function BlueprintCanvasInner(props: BlueprintCanvasProps) {
  const { project, view, scan, replayMeta, onView, onEnter, onStep, onSelectStation, onSelectLink, onConnect, relayoutSignal } = props;
  const reactFlow = useReactFlow();
  const [localSelectedStation, setLocalSelectedStation] = useState<string | undefined>(undefined);
  const [localSelectedPort, setLocalSelectedPort] = useState<string | undefined>(undefined);
  const [connectingFrom, setConnectingFrom] = useState<OnConnectStartParams | null>(null);
  const [connectError, setConnectError] = useState<{ message: string; x: number; y: number } | null>(null);
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const lastViewKeyRef = useRef<string>("");
  const lastRelayoutRef = useRef<number | undefined>(relayoutSignal);

  const selectedStation = view.selected_station ?? localSelectedStation;
  const selectedPort = view.selected_port ?? localSelectedPort;

  // Auto-fold large / multi-region projects on first open without touching spec
  useEffect(() => {
    if (view.level === "station" || view.auto_folded_initialized || project.stations.length === 0) return;
    const regions = Array.from(new Set(project.stations.map(s => s.region).filter((r): r is string => Boolean(r))));
    if ((project.stations.length >= 6 || regions.length >= 2) && regions.length > 0) {
      const merged = Array.from(new Set([...(view.collapsed || []), ...regions]));
      onView({ ...view, collapsed: merged, auto_folded_initialized: true });
    } else {
      onView({ ...view, auto_folded_initialized: true });
    }
  }, [project.stations, view, onView]);

  const handleSelectStation = useCallback(
    (station: string, port?: string) => {
      setLocalSelectedStation(station);
      setLocalSelectedPort(port);
      if (onSelectStation) {
        onSelectStation(station, port);
      } else {
        onView({ ...view, selected_station: station, selected_port: port });
      }
    },
    [onSelectStation, onView, view],
  );

  const handleSelectLink = useCallback(
    (linkId: string) => {
      if (onSelectLink) onSelectLink(linkId);
      else onView({ ...view, selected_link: linkId });
    },
    [onSelectLink, onView, view],
  );

  const validateConnection = useCallback(
    (connection: Connection): { valid: boolean; reason?: string } => {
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
        if (connection.sourceHandle !== "next" || connection.targetHandle !== "in") {
          return { valid: false, reason: "只能从步骤顺序出口 (next) 连接到目标步骤入口 (in)" };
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
        return { valid: false, reason: "请选择工站上的具体端口（而非通用连接点）" };
      }
      if (fromPort.direction !== "out" || toPort.direction !== "in") {
        return { valid: false, reason: "只能从输出端连接到输入端" };
      }
      if (fromPort.type !== toPort.type) {
        return { valid: false, reason: `类型不匹配：${fromPort.type} 不能连 ${toPort.type}` };
      }
      return { valid: true };
    },
    [project.stations, view.level],
  );

  const compatibleHandles = useMemo(() => {
    if (!connectingFrom || !connectingFrom.nodeId || !connectingFrom.handleId) return null;
    const set = new Set<string>();
    if (view.level === "station") return set;
    if (!connectingFrom.nodeId.startsWith("station:")) return set;
    const srcName = connectingFrom.nodeId.replace("station:", "");
    const srcPort = project.stations.find(s => s.station === srcName)?.ports[connectingFrom.handleId];
    if (!srcPort || srcPort.direction !== "out") return set;
    for (const st of project.stations) {
      if (st.station === srcName) continue;
      for (const [pName, p] of Object.entries(st.ports || {})) {
        if (p.direction === "in" && p.type === srcPort.type) {
          set.add(`station:${st.station}:${pName}`);
        }
      }
    }
    return set;
  }, [connectingFrom, project.stations, view.level]);

  const projectGraph = useMemo(
    () =>
      view.level === "station"
        ? { nodes: [], edges: [], expandedRelations: [] as string[] }
        : computeProjectGraph(
            props,
            selectedStation,
            selectedPort,
            compatibleHandles,
            Boolean(connectingFrom),
            handleSelectStation,
            handleSelectLink,
          ),
    [props, view.level, selectedStation, selectedPort, compatibleHandles, connectingFrom, handleSelectStation, handleSelectLink],
  );

  const stepGraph = useMemo(
    () =>
      view.level === "station"
        ? computeStepGraph(props, Boolean(connectingFrom))
        : { nodes: [], edges: [], station: null },
    [props, view.level, connectingFrom],
  );

  const activeGraph = view.level === "station" ? stepGraph : projectGraph;
  const [nodes, setNodes, onNodesChange] = useNodesState(activeGraph.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(activeGraph.edges);

  useEffect(() => {
    setNodes(activeGraph.nodes);
    setEdges(activeGraph.edges);
  }, [activeGraph.nodes, activeGraph.edges, setNodes, setEdges]);

  // Viewport restoration when switching levels / stations
  const viewKey = `${view.level || "project"}:${view.station || ""}`;
  useEffect(() => {
    if (lastViewKeyRef.current === viewKey) return;
    lastViewKeyRef.current = viewKey;
    const id = window.requestAnimationFrame(() => {
      if (view.viewport) {
        void reactFlow.setViewport(view.viewport, { duration: 0 });
      } else {
        void reactFlow.fitView({ padding: 0.16, duration: 150 });
      }
    });
    return () => window.cancelAnimationFrame(id);
  }, [viewKey, view.viewport, reactFlow]);

  // Explicit relayout trigger
  useEffect(() => {
    if (relayoutSignal === undefined || relayoutSignal === lastRelayoutRef.current) return;
    lastRelayoutRef.current = relayoutSignal;
    const nextPositions: Record<string, { x: number; y: number }> = { ...(view.positions || {}) };
    activeGraph.nodes.forEach((node, idx) => {
      const key = view.level === "station" ? `${view.station}:${node.id}` : node.id;
      nextPositions[key] = { x: 90 + (idx % 4) * 340, y: 70 + Math.floor(idx / 4) * 270 };
    });
    onView({ ...view, positions: nextPositions, viewport: undefined });
    window.requestAnimationFrame(() => {
      void reactFlow.fitView({ padding: 0.18, duration: 200 });
    });
  }, [relayoutSignal, activeGraph.nodes, view, onView, reactFlow]);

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

      if (!check.valid && check.reason) {
        const x = rect ? Math.min(rect.width - 260, Math.max(12, clientX - rect.left + 10)) : 24;
        const y = rect ? Math.min(rect.height - 64, Math.max(12, clientY - rect.top - 18)) : 24;
        setConnectError({ message: check.reason, x, y });
      }
    },
    [connectingFrom, validateConnection],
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
        const nextExpanded = Array.from(new Set([...(view.expanded_relations || []), data.relation]));
        onView({ ...view, expanded_relations: nextExpanded, selected_link: data.linkId });
        if (data.linkId && onSelectLink) onSelectLink(data.linkId);
      } else if (data?.kind === "link" && data.linkId) {
        handleSelectLink(data.linkId);
      }
    },
    [view, onView, onSelectLink, handleSelectLink],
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
        onView({ ...view, level: "project", station: undefined, selected_step: undefined });
      }
    },
    [view, selectedStation, onEnter, onStep, onView],
  );

  const currentStationGuards = stepGraph.station?.guards || [];
  const expandedRelations = view.expanded_relations || [];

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
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        defaultViewport={view.viewport || { x: 0, y: 0, zoom: 1 }}
        minZoom={0.2}
        maxZoom={2}
        isValidConnection={conn => validateConnection(conn as Connection).valid}
        onConnectStart={handleConnectStart}
        onConnectEnd={handleConnectEnd}
        onConnect={conn => {
          const check = validateConnection(conn);
          if (check.valid) onConnect(conn);
        }}
        onEdgeClick={handleEdgeClick}
        onPaneClick={() => {
          setConnectError(null);
          if (view.level !== "station" && selectedStation) {
            setLocalSelectedStation(undefined);
            setLocalSelectedPort(undefined);
            if (onSelectStation) onSelectStation("");
            else onView({ ...view, selected_station: undefined, selected_port: undefined, selected_link: undefined });
          }
        }}
        onNodeDragStop={(_, node) => {
          const key = view.level === "station" ? `${view.station}:${node.id}` : node.id;
          onView({ ...view, positions: { ...view.positions, [key]: node.position } });
        }}
        onMoveEnd={(_, viewport) => onView({ ...view, viewport })}
      >
        <Background color="#d5dcd0" gap={24} size={1} />
        <Controls showInteractive={false} />

        {view.level === "station" && currentStationGuards.length > 0 && (
          <Panel position="top-left" className="bp-guards-banner">
            <strong>常驻监视（Guards）</strong>
            <small>生效范围：全程监视（故障步 / no_guard 除外）</small>
            <ul>
              {currentStationGuards.map((g, idx) => (
                <li key={idx}>
                  <code>{g.if}</code> →{" "}
                  {g.goto !== undefined
                    ? `跳至步 ${g.goto}`
                    : g.call
                      ? `调用 ${g.call}`
                      : g.alarm
                        ? `报警 ${g.alarm.component}.${g.alarm.problem}`
                        : "执行动作"}
                </li>
              ))}
            </ul>
          </Panel>
        )}

        {view.level !== "station" && expandedRelations.length > 0 && (
          <Panel position="top-left" className="bp-expanded-bar">
            <span>已展开业务关系：</span>
            {expandedRelations.map(rel => (
              <button
                key={rel}
                type="button"
                onClick={() =>
                  onView({
                    ...view,
                    expanded_relations: expandedRelations.filter(item => item !== rel),
                  })
                }
              >
                {rel} · 收起 ×
              </button>
            ))}
          </Panel>
        )}

        {scan && (
          <Panel position="top-right" className="bp-replay-banner">
            <strong>回放证据</strong>
            <span>{replayMeta?.scenarioName || "当前回放场景"}</span>
            <code>扫描 #{(replayMeta?.scanIndex ?? scan.scan) + 1}</code>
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
    </div>
  );
}

export function BlueprintCanvas(props: BlueprintCanvasProps) {
  return (
    <ReactFlowProvider>
      <BlueprintCanvasInner {...props} />
    </ReactFlowProvider>
  );
}
