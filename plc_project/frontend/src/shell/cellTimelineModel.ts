import type {
  BlueprintProject,
  BlueprintStation,
  FlowNodeInstance,
  StationLink,
  StationStep,
  StepStatement,
} from "../state/stationWorkspace";
import {
  actionText,
  groups,
  labelOf,
  readable,
  references,
  type Frame,
  type PathGroup,
} from "./deviceModel";

export type CellLane = {
  station: string;
  name: string;
  number: number;
  role: "process" | "station";
  stationType?: string | null;
  instanceLabel?: string;
  flowBadges: { id: string; badge: string; template: string; label: string; detached?: boolean }[];
};

export type CellProcessHandshake = {
  linkId: string;
  fromStation: string;
  fromPort: string;
  toStation: string;
  toPort: string;
  label: string;
  role: StationLink["role"];
};

export type CellProcessBlock = {
  id: string;
  stageIndex: number;
  station: string;
  stationName: string;
  step: number;
  stepName: string;
  title: string;
  summary: string;
  durationMs: number;
  timeoutMs?: number;
  kind: "orchestrator" | "action" | "pick" | "place" | "wait";
  flowBadge?: string;
  flowNodeId?: string;
  branchEntry?: number;
  active?: boolean;
};

export type CellProcessStage = {
  index: number;
  title: string;
  orchestratorStation?: string;
  orchestratorStep?: number;
  parallel: boolean;
  blocks: CellProcessBlock[];
  handshakes: CellProcessHandshake[];
};

export type CellProcessModel = {
  lanes: CellLane[];
  stages: CellProcessStage[];
  totalFlowNodes: number;
  parallelStageCount: number;
};

export type TimingBarKind = "idle" | "action" | "wait" | "interlock" | "fault";

export type CellTimingBar = {
  id: string;
  station: string;
  stationName: string;
  step: number;
  stepName: string;
  label: string;
  startMs: number;
  durationMs: number;
  timeoutMs?: number;
  kind: TimingBarKind;
  flowBadge?: string;
  isZoneOccupied?: boolean;
  frameStartIndex?: number;
  frameEndIndex?: number;
};

export type CellTimingArrow = {
  id: string;
  linkId?: string;
  fromStation: string;
  toStation: string;
  fromStep?: number;
  toStep?: number;
  atMs: number;
  label: string;
  role: StationLink["role"];
};

export type CellInterferenceBand = {
  id: string;
  startMs: number;
  endMs: number;
  label: string;
  stations: string[];
};

export type CellTimingSummary = {
  mode: "design" | "replay";
  estimatedCycleMs: number;
  criticalStation?: string;
  criticalStationName?: string;
  handshakeCount: number;
  interferenceWindows: number;
  bottleneckStep?: { station: string; stationName: string; step: number; name: string; durationMs: number };
};

export type CellTimingModel = {
  mode: "design" | "replay";
  lanes: CellLane[];
  bars: CellTimingBar[];
  arrows: CellTimingArrow[];
  zoneBands: CellInterferenceBand[];
  summary: CellTimingSummary;
  frameTimesMs?: number[];
};

export type StationTimingStep = {
  step: number;
  name: string;
  readableName: string;
  startMs: number;
  nominalMs: number;
  timeoutMs?: number;
  afterMs?: number;
  stableMs: number;
  kind: TimingBarKind;
  isLocked: boolean;
  isZoneOccupied: boolean;
  waitSummary: string;
};

export type StationTimingTrackSegment = {
  startMs: number;
  endMs: number;
  state: "high" | "low" | "active" | "wait" | "unknown";
  text: string;
};

export type StationTimingTrack = {
  key: string;
  label: string;
  kind: "port_in" | "port_out" | "device" | "var";
  segments: StationTimingTrackSegment[];
};

export type StationDesignTiming = {
  branchTitle: string;
  branchEntry: number;
  totalMs: number;
  steps: StationTimingStep[];
  tracks: StationTimingTrack[];
};

export function parseDurationMs(raw?: string | number | null): number | null {
  if (raw == null) return null;
  if (typeof raw === "number") {
    return Number.isFinite(raw) && raw > 0 ? Math.round(raw) : null;
  }
  const text = String(raw).trim().toLowerCase();
  if (!text) return null;
  const match = text.match(/(\d+(?:\.\d+)?)\s*(ms|s|m)?$/i);
  if (!match) return null;
  const value = Number(match[1]);
  if (!Number.isFinite(value) || value <= 0) return null;
  const unit = (match[2] || "ms").toLowerCase();
  if (unit === "s") return Math.round(value * 1000);
  if (unit === "m") return Math.round(value * 60000);
  return Math.round(value);
}

function flowBadgeShort(fn: FlowNodeInstance): string {
  if (fn.detached) return "已拆解";
  if (fn.template.includes("pick")) return `STD-PICK v${fn.version}`;
  if (fn.template.includes("place")) return `STD-PLACE v${fn.version}`;
  return `${fn.template} v${fn.version}`;
}

function stationTitle(st: BlueprintStation): string {
  return st.name || st.station;
}

export function buildCellLanes(project: BlueprintProject): CellLane[] {
  const ordered = [...project.stations].sort((a, b) => {
    const ar = a.role === "process" ? 0 : 1;
    const br = b.role === "process" ? 0 : 1;
    if (ar !== br) return ar - br;
    return (a.number ?? 0) - (b.number ?? 0);
  });
  return ordered.map((st) => {
    const instCount = st.instances?.length ?? 0;
    const instIdx = instCount > 1 ? (st.instances?.findIndex((i) => i.station === st.station) ?? -1) + 1 : 0;
    return {
      station: st.station,
      name: stationTitle(st),
      number: st.number ?? 0,
      role: st.role === "process" ? "process" : "station",
      stationType: st.station_type,
      instanceLabel: instCount > 1 && instIdx > 0 ? `实例 ${instIdx}/${instCount}` : undefined,
      flowBadges: (st.flow_nodes || []).map((fn) => ({
        id: fn.id,
        badge: flowBadgeShort(fn),
        template: fn.template,
        label: fn.label || flowBadgeShort(fn),
        detached: fn.detached,
      })),
    };
  });
}

function collectPortRefsFromStep(st: BlueprintStation, step: StationStep): string[] {
  const out = new Set<string>();
  const scanExpr = (expr?: string) => {
    if (!expr) return;
    const tree = st.condition_trees?.[expr];
    if (tree) {
      for (const r of references(tree)) {
        if (r.startsWith("Port.")) out.add(r.slice(5));
      }
    }
    const matches = expr.match(/\bPort\.([A-Za-z0-9_]+)\b/g);
    if (matches) {
      for (const m of matches) out.add(m.slice(5));
    }
  };
  const scanStatements = (items?: StepStatement[]) => {
    for (const stmt of items || []) {
      if (stmt.set?.startsWith("Port.")) out.add(stmt.set.slice(5));
      if (stmt.if) scanExpr(stmt.if);
      if (stmt.do?.length) scanStatements(stmt.do);
    }
  };
  scanExpr(step.wait);
  for (const h of step.when || []) {
    scanExpr(h.if);
    scanStatements(h.do);
  }
  scanStatements(step.do);
  scanStatements(step.then);
  return [...out];
}

function stepNominalDurationMs(st: BlueprintStation, step: StationStep): number {
  const afterMs = parseDurationMs(step.after);
  if (afterMs) return afterMs;
  if (step.stable_ms > 0) return step.stable_ms;
  const stableMs = parseDurationMs(step.stable);
  if (stableMs) return stableMs;
  const refs = collectPortRefsFromStep(st, step);
  if (step.wait && refs.some((p) => /ack|done|ready|present|empty/i.test(p))) return 260;
  if ((step.do || []).some((s) => Boolean(s.call))) return 420;
  if (step.wait) return 280;
  return 180;
}

function isZoneClearResetStep(step: StationStep): boolean {
  const setsFalse = [...(step.do || []), ...(step.then || [])].some(
    (s) => s.set && /Zone_Clear/i.test(s.set) && (s.value === false || s.value === 0 || s.value === "FALSE"),
  );
  if (setsFalse) return true;
  const waitsFalse = Boolean(step.wait && /Zone_Clear\s*=\s*(FALSE|0)/i.test(step.wait));
  if (waitsFalse) return true;
  return /干涉|切入|抓取|释放|脱出|落位/.test(step.name || "");
}

function isWaitLikeStep(step: StationStep): boolean {
  if (step.wait && !(step.do || []).some((s) => Boolean(s.call))) return true;
  return /等待|应答|核验|待机/.test(step.name || "");
}

function classifyBranchKind(flow?: FlowNodeInstance | null, branchTitle?: string): CellProcessBlock["kind"] {
  if (flow?.template.includes("pick") || /取料|取工具/.test(branchTitle || "")) return "pick";
  if (flow?.template.includes("place") || /放料|放回|还/.test(branchTitle || "")) return "place";
  return "action";
}

function branchForPort(st: BlueprintStation, targetPort: string): PathGroup | undefined {
  const list = groups(st).filter((g) => !g.special);
  const direct = list.find(
    (g) =>
      g.condition?.includes(`Port.${targetPort}`) ||
      g.steps.some((s) => collectPortRefsFromStep(st, s).includes(targetPort)),
  );
  return direct || list[0];
}

function flowNodeForStep(st: BlueprintStation, stepNo: number): FlowNodeInstance | undefined {
  return (st.flow_nodes || []).find((fn) => stepNo >= fn.step_range[0] && stepNo <= fn.step_range[1]);
}

function resolveFlowNodePairs(project: BlueprintProject): {
  handStation: BlueprintStation;
  handFlow: FlowNodeInstance;
  station: BlueprintStation;
  stationFlow: FlowNodeInstance;
}[] {
  const stMap = new Map(project.stations.map((s) => [s.station, s]));
  const pairs: {
    handStation: BlueprintStation;
    handFlow: FlowNodeInstance;
    station: BlueprintStation;
    stationFlow: FlowNodeInstance;
  }[] = [];
  const seen = new Set<string>();
  for (const st of project.stations) {
    for (const fn of st.flow_nodes || []) {
      if (fn.role !== "station" || !fn.peer_station) continue;
      const peer = stMap.get(fn.peer_station);
      if (!peer) continue;
      const peerFlow =
        (peer.flow_nodes || []).find((pf) => pf.id === fn.peer_node_id || (pf.peer_station === st.station && pf.template === fn.template)) ||
        (peer.flow_nodes || []).find((pf) => pf.role === "hand");
      if (!peerFlow) continue;
      const key = `${peer.station}:${peerFlow.id}->${st.station}:${fn.id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      pairs.push({ handStation: peer, handFlow: peerFlow, station: st, stationFlow: fn });
    }
  }
  return pairs;
}

export function buildCellProcessModel(project: BlueprintProject): CellProcessModel {
  const lanes = buildCellLanes(project);
  const stMap = new Map(project.stations.map((s) => [s.station, s]));
  const links = Object.entries(project.links || {});
  const orch = project.stations.find((s) => s.role === "process");
  const stages: CellProcessStage[] = [];
  const representedFlowIds = new Set<string>();

  if (orch) {
    const mainGroups = groups(orch).filter((g) => !g.special);
    const orchSteps = mainGroups.flatMap((g) => g.steps);
    orchSteps.forEach((step, idx) => {
      const blocks: CellProcessBlock[] = [];
      const handshakes: CellProcessHandshake[] = [];
      const touchedPorts = collectPortRefsFromStep(orch, step);
      const targetStations = new Set<string>();

      for (const [linkId, link] of links) {
        const [srcSt, srcPort] = link.source.split(".");
        const [tgtSt, tgtPort] = link.target.split(".");
        if (srcSt === orch.station && touchedPorts.includes(srcPort)) {
          handshakes.push({
            linkId,
            fromStation: srcSt,
            fromPort: srcPort,
            toStation: tgtSt,
            toPort: tgtPort,
            label: link.relation || srcPort,
            role: link.role,
          });
          if (tgtSt !== orch.station) targetStations.add(tgtSt);
        } else if (tgtSt === orch.station && touchedPorts.includes(tgtPort)) {
          handshakes.push({
            linkId,
            fromStation: srcSt,
            fromPort: srcPort,
            toStation: tgtSt,
            toPort: tgtPort,
            label: link.relation || tgtPort,
            role: link.role,
          });
          if (srcSt !== orch.station) targetStations.add(srcSt);
        }
      }

      blocks.push({
        id: `${orch.station}:${step.step}`,
        stageIndex: idx,
        station: orch.station,
        stationName: stationTitle(orch),
        step: step.step,
        stepName: step.name,
        title: readable(orch, step.name),
        summary: step.wait
          ? `等待 ${readable(orch, step.wait)}`
          : (step.do || []).map(actionText).join("；") || "调度步序转换",
        durationMs: stepNominalDurationMs(orch, step),
        timeoutMs: step.timeout_ms,
        kind: "orchestrator",
      });

      for (const peerSid of targetStations) {
        const peer = stMap.get(peerSid);
        if (!peer) continue;
        const matchedLink = handshakes.find((h) => h.toStation === peerSid || h.fromStation === peerSid);
        const peerPort = matchedLink
          ? matchedLink.toStation === peerSid
            ? matchedLink.toPort
            : matchedLink.fromPort
          : "";
        const peerBranch = peerPort ? branchForPort(peer, peerPort) : groups(peer).filter((g) => !g.special)[0];
        const firstStep = peerBranch?.steps[0] || peer.steps[0];
        if (!firstStep) continue;
        const fn = flowNodeForStep(peer, firstStep.step);
        if (fn) representedFlowIds.add(`${peer.station}:${fn.id}`);
        const dur = (peerBranch?.steps || [firstStep]).reduce(
          (sum, s) => sum + stepNominalDurationMs(peer, s),
          0,
        );
        blocks.push({
          id: `${peer.station}:${firstStep.step}:stage-${idx}`,
          stageIndex: idx,
          station: peer.station,
          stationName: stationTitle(peer),
          step: firstStep.step,
          stepName: firstStep.name,
          title: peerBranch?.title ? readable(peer, peerBranch.title) : readable(peer, firstStep.name),
          summary: `${peerBranch?.steps.length ?? 1} 步 · ${readable(peer, firstStep.name)}`,
          durationMs: dur,
          timeoutMs: firstStep.timeout_ms,
          kind: classifyBranchKind(fn, peerBranch?.title),
          flowBadge: fn ? flowBadgeShort(fn) : undefined,
          flowNodeId: fn?.id,
          branchEntry: peerBranch?.entry,
        });
      }

      stages.push({
        index: idx,
        title: readable(orch, step.name),
        orchestratorStation: orch.station,
        orchestratorStep: step.step,
        parallel: targetStations.size > 1,
        blocks,
        handshakes,
      });
    });
  }

  // Add paired flow_nodes (STD-PICK / STD-PLACE) that are not already covered as orchestrator sub-blocks
  const flowPairs = resolveFlowNodePairs(project);
  for (const pair of flowPairs) {
    const key = `${pair.station.station}:${pair.stationFlow.id}`;
    if (representedFlowIds.has(key) && orch) continue;
    const stageIdx = stages.length;
    const handSteps = pair.handStation.steps.filter(
      (s) => s.step >= pair.handFlow.step_range[0] && s.step <= pair.handFlow.step_range[1],
    );
    const stSteps = pair.station.steps.filter(
      (s) => s.step >= pair.stationFlow.step_range[0] && s.step <= pair.stationFlow.step_range[1],
    );
    const handFirst = handSteps[0] || pair.handStation.steps[0];
    const stFirst = stSteps[0] || pair.station.steps[0];
    const handDur = handSteps.reduce((acc, s) => acc + stepNominalDurationMs(pair.handStation, s), 0) || 800;
    const stDur = stSteps.reduce((acc, s) => acc + stepNominalDurationMs(pair.station, s), 0) || 800;

    const handshakes: CellProcessHandshake[] = [];
    for (const [linkId, link] of links) {
      const [srcSt, srcPort] = link.source.split(".");
      const [tgtSt, tgtPort] = link.target.split(".");
      const matchesPair =
        (srcSt === pair.handStation.station && tgtSt === pair.station.station) ||
        (srcSt === pair.station.station && tgtSt === pair.handStation.station);
      if (matchesPair) {
        handshakes.push({
          linkId,
          fromStation: srcSt,
          fromPort: srcPort,
          toStation: tgtSt,
          toPort: tgtPort,
          label: link.relation || srcPort,
          role: link.role,
        });
      }
    }

    const kind = classifyBranchKind(pair.stationFlow, pair.stationFlow.label);
    const blocks: CellProcessBlock[] = [];
    if (handFirst) {
      blocks.push({
        id: `${pair.handStation.station}:${handFirst.step}:flow-${pair.handFlow.id}`,
        stageIndex: stageIdx,
        station: pair.handStation.station,
        stationName: stationTitle(pair.handStation),
        step: handFirst.step,
        stepName: handFirst.name,
        title: pair.handFlow.label || `执行器侧 · ${flowBadgeShort(pair.handFlow)}`,
        summary: `${handSteps.length} 步握手（步 ${pair.handFlow.step_range[0]}–${pair.handFlow.step_range[1]}）`,
        durationMs: handDur,
        kind,
        flowBadge: flowBadgeShort(pair.handFlow),
        flowNodeId: pair.handFlow.id,
        branchEntry: pair.handFlow.step_range[0],
      });
    }
    if (stFirst) {
      blocks.push({
        id: `${pair.station.station}:${stFirst.step}:flow-${pair.stationFlow.id}`,
        stageIndex: stageIdx,
        station: pair.station.station,
        stationName: stationTitle(pair.station),
        step: stFirst.step,
        stepName: stFirst.name,
        title: pair.stationFlow.label || `工位侧 · ${flowBadgeShort(pair.stationFlow)}`,
        summary: `${stSteps.length} 步响应（步 ${pair.stationFlow.step_range[0]}–${pair.stationFlow.step_range[1]}）`,
        durationMs: stDur,
        kind,
        flowBadge: flowBadgeShort(pair.stationFlow),
        flowNodeId: pair.stationFlow.id,
        branchEntry: pair.stationFlow.step_range[0],
      });
    }
    if (blocks.length) {
      stages.push({
        index: stageIdx,
        title: pair.stationFlow.label || `${stationTitle(pair.handStation)} ↔ ${stationTitle(pair.station)}`,
        parallel: true,
        blocks,
        handshakes,
      });
    }
  }

  // Fallback when neither orchestrator nor paired flow_nodes generated any stages
  if (!stages.length) {
    lanes.forEach((lane, idx) => {
      const st = stMap.get(lane.station);
      if (!st || !st.steps.length) return;
      const g = groups(st).filter((item) => !item.special)[0];
      const steps = g?.steps || st.steps;
      const first = steps[0];
      stages.push({
        index: idx,
        title: `${lane.name} · ${readable(st, g?.title || first.name)}`,
        parallel: false,
        blocks: [
          {
            id: `${st.station}:${first.step}`,
            stageIndex: idx,
            station: st.station,
            stationName: lane.name,
            step: first.step,
            stepName: first.name,
            title: readable(st, g?.title || first.name),
            summary: `${steps.length} 个顺序步`,
            durationMs: steps.reduce((acc, s) => acc + stepNominalDurationMs(st, s), 0),
            kind: "action",
            branchEntry: g?.entry,
          },
        ],
        handshakes: [],
      });
    });
  }

  return {
    lanes,
    stages,
    totalFlowNodes: project.stations.reduce((n, st) => n + (st.flow_nodes?.length || 0), 0),
    parallelStageCount: stages.filter((s) => s.parallel).length,
  };
}

export function buildCellTimingModel(project: BlueprintProject, frames?: Frame[]): CellTimingModel {
  const lanes = buildCellLanes(project);
  const stMap = new Map(project.stations.map((s) => [s.station, s]));

  if (frames && frames.length > 0) {
    const frameTimesMs: number[] = [];
    let acc = 0;
    for (let i = 0; i < frames.length; i++) {
      frameTimesMs.push(acc);
      acc += Math.max(10, frames[i]?.dt_ms ?? 20);
    }
    const totalMs = Math.max(10, acc);
    const bars: CellTimingBar[] = [];
    const zoneBands: CellInterferenceBand[] = [];

    for (const lane of lanes) {
      const st = stMap.get(lane.station);
      if (!st) continue;
      let startIdx = 0;
      while (startIdx < frames.length) {
        const sample = frames[startIdx]?.stations[lane.station];
        const stepNo = sample?.step ?? -1;
        let endIdx = startIdx + 1;
        while (endIdx < frames.length && frames[endIdx]?.stations[lane.station]?.step === stepNo) {
          endIdx++;
        }
        const startMs = frameTimesMs[startIdx];
        const endMs = endIdx < frames.length ? frameTimesMs[endIdx] : totalMs;
        const stepObj = st.steps.find((s) => s.step === stepNo);
        const fn = stepNo >= 0 ? flowNodeForStep(st, stepNo) : undefined;
        const hasFault = frames
          .slice(startIdx, endIdx)
          .some((f) => f.stations[lane.station]?.state === "fault" || Boolean(f.stations[lane.station]?.alarm));
        const hasZoneOcc =
          (stepObj && isZoneClearResetStep(stepObj)) ||
          frames.slice(startIdx, endIdx).some((f) => {
            const ports = f.stations[lane.station]?.ports || {};
            return ports.H2S_Zone_Clear === false || ports.Zone_Clear === false;
          });
        bars.push({
          id: `replay:${lane.station}:${startIdx}:${stepNo}`,
          station: lane.station,
          stationName: lane.name,
          step: stepNo,
          stepName: stepObj?.name || sample?.name || `步 ${stepNo}`,
          label: stepObj ? readable(st, stepObj.name) : sample?.name || `步 ${stepNo}`,
          startMs,
          durationMs: Math.max(10, endMs - startMs),
          timeoutMs: stepObj?.timeout_ms,
          kind: hasFault
            ? "fault"
            : hasZoneOcc
              ? "interlock"
              : sample?.state === "idle"
                ? "idle"
                : stepObj && isWaitLikeStep(stepObj)
                  ? "wait"
                  : "action",
          flowBadge: fn ? flowBadgeShort(fn) : undefined,
          isZoneOccupied: hasZoneOcc,
          frameStartIndex: startIdx,
          frameEndIndex: endIdx - 1,
        });
        if (hasZoneOcc) {
          zoneBands.push({
            id: `zone:${lane.station}:${startIdx}`,
            startMs,
            endMs,
            label: `${lane.name} 干涉区占用`,
            stations: [lane.station],
          });
        }
        startIdx = endIdx;
      }
    }

    const arrows: CellTimingArrow[] = [];
    const linkEntries = Object.entries(project.links || {});
    for (let i = 1; i < frames.length; i++) {
      const prev = frames[i - 1];
      const curr = frames[i];
      for (const [linkId, link] of linkEntries) {
        const [fromStation, fromPort] = link.source.split(".");
        const [toStation] = link.target.split(".");
        const prevVal = prev.links?.[linkId] ?? prev.stations[fromStation]?.ports?.[fromPort];
        const currVal = curr.links?.[linkId] ?? curr.stations[fromStation]?.ports?.[fromPort];
        if (!prevVal && currVal) {
          arrows.push({
            id: `r-arrow:${linkId}:${i}`,
            linkId,
            fromStation,
            toStation,
            fromStep: curr.stations[fromStation]?.step,
            toStep: curr.stations[toStation]?.step,
            atMs: frameTimesMs[i],
            label: link.relation || fromPort,
            role: link.role,
          });
        }
      }
    }

    const bottleneck = [...bars].sort((a, b) => b.durationMs - a.durationMs)[0];
    return {
      mode: "replay",
      lanes,
      bars,
      arrows,
      zoneBands,
      frameTimesMs,
      summary: {
        mode: "replay",
        estimatedCycleMs: totalMs,
        criticalStation: bottleneck?.station,
        criticalStationName: bottleneck?.stationName,
        handshakeCount: arrows.length,
        interferenceWindows: zoneBands.length,
        bottleneckStep: bottleneck
          ? {
              station: bottleneck.station,
              stationName: bottleneck.stationName,
              step: bottleneck.step,
              name: bottleneck.label,
              durationMs: bottleneck.durationMs,
            }
          : undefined,
      },
    };
  }

  // Design-time synthesis from process stages + step durations + links + flow_nodes
  const processModel = buildCellProcessModel(project);
  const bars: CellTimingBar[] = [];
  const arrows: CellTimingArrow[] = [];
  const zoneBands: CellInterferenceBand[] = [];
  let cursorMs = 0;

  for (const stage of processModel.stages) {
    let stageMaxMs = 240;
    const stageStart = cursorMs;

    for (const block of stage.blocks) {
      const st = stMap.get(block.station);
      if (!st) continue;
      let blockSteps: StationStep[] = [];
      if (block.kind === "orchestrator" && stage.orchestratorStep != null) {
        const s = st.steps.find((item) => item.step === stage.orchestratorStep);
        if (s) blockSteps = [s];
      } else if (block.flowNodeId) {
        const fn = (st.flow_nodes || []).find((f) => f.id === block.flowNodeId);
        if (fn) {
          blockSteps = st.steps.filter((s) => s.step >= fn.step_range[0] && s.step <= fn.step_range[1]);
        }
      }
      if (!blockSteps.length && block.branchEntry != null) {
        const g = groups(st).find((item) => item.entry === block.branchEntry);
        if (g) blockSteps = g.steps;
      }
      if (!blockSteps.length) {
        const fallback = st.steps.find((item) => item.step === block.step);
        if (fallback) blockSteps = [fallback];
      }

      let localMs = 0;
      let zoneStart: number | null = null;
      let zoneEnd: number | null = null;

      blockSteps.forEach((s, stepIdx) => {
        const dur = stepNominalDurationMs(st, s);
        const startMs = stageStart + localMs;
        const fn = flowNodeForStep(st, s.step);
        const zoneOcc = isZoneClearResetStep(s);
        bars.push({
          id: `design:${st.station}:${stage.index}:${s.step}:${stepIdx}`,
          station: st.station,
          stationName: stationTitle(st),
          step: s.step,
          stepName: s.name,
          label: readable(st, s.name),
          startMs,
          durationMs: dur,
          timeoutMs: s.timeout_ms,
          kind: zoneOcc
            ? "interlock"
            : s.step === st.initial_step && stepIdx === 0 && blockSteps.length > 1
              ? "idle"
              : isWaitLikeStep(s)
                ? "wait"
                : "action",
          flowBadge: fn ? flowBadgeShort(fn) : undefined,
          isZoneOccupied: zoneOcc,
        });
        if (zoneOcc) {
          if (zoneStart === null) zoneStart = startMs;
          zoneEnd = startMs + dur;
        }
        localMs += dur;
      });

      if (zoneStart !== null && zoneEnd !== null && zoneEnd > zoneStart) {
        zoneBands.push({
          id: `dzone:${st.station}:${stage.index}`,
          startMs: zoneStart,
          endMs: zoneEnd,
          label: `${stationTitle(st)} 干涉区占用 (Zone_Clear=0)`,
          stations: [st.station],
        });
      }
      if (localMs > stageMaxMs) stageMaxMs = localMs;
    }

    stage.handshakes.forEach((hs, hIdx) => {
      const ratio = stage.handshakes.length > 1 ? (hIdx + 1) / (stage.handshakes.length + 1) : 0.35;
      arrows.push({
        id: `darrow:${stage.index}:${hs.linkId}:${hIdx}`,
        linkId: hs.linkId,
        fromStation: hs.fromStation,
        toStation: hs.toStation,
        atMs: Math.round(stageStart + stageMaxMs * (hs.role === "ack" ? Math.min(0.85, ratio + 0.25) : ratio)),
        label: hs.fromPort,
        role: hs.role,
      });
    });

    cursorMs = stageStart + stageMaxMs;
  }

  const totalCycleMs = Math.max(100, cursorMs);
  const stationBusy = new Map<string, number>();
  for (const bar of bars) {
    if (bar.kind !== "idle") {
      stationBusy.set(bar.station, (stationBusy.get(bar.station) || 0) + bar.durationMs);
    }
  }
  const criticalEntry = [...stationBusy.entries()].sort((a, b) => b[1] - a[1])[0];
  const criticalSt = criticalEntry ? stMap.get(criticalEntry[0]) : undefined;
  const bottleneck = [...bars].sort((a, b) => b.durationMs - a.durationMs)[0];

  return {
    mode: "design",
    lanes,
    bars,
    arrows,
    zoneBands,
    summary: {
      mode: "design",
      estimatedCycleMs: totalCycleMs,
      criticalStation: criticalSt?.station,
      criticalStationName: criticalSt ? stationTitle(criticalSt) : undefined,
      handshakeCount: arrows.length,
      interferenceWindows: zoneBands.length,
      bottleneckStep: bottleneck
        ? {
            station: bottleneck.station,
            stationName: bottleneck.stationName,
            step: bottleneck.step,
            name: bottleneck.label,
            durationMs: bottleneck.durationMs,
          }
        : undefined,
    },
  };
}

function collectGroupSignals(st: BlueprintStation, groupSteps: StationStep[]): { key: string; kind: StationTimingTrack["kind"] }[] {
  const found = new Map<string, StationTimingTrack["kind"]>();
  const addKey = (raw: string, preferredKind?: StationTimingTrack["kind"]) => {
    const k = raw.trim();
    if (!k) return;
    if (k.startsWith("Port.")) {
      const portName = k.slice(5);
      const dir = st.ports?.[portName]?.direction;
      found.set(k, dir === "out" ? "port_out" : "port_in");
      return;
    }
    if (k.startsWith("Param.") || k.startsWith("Host.")) return;
    if (preferredKind) {
      found.set(k, preferredKind);
      return;
    }
    const devBase = k.split(".")[0].split("[")[0];
    if (st.devices?.[devBase]) {
      found.set(k, "device");
    } else if (st.vars?.[k] || k.includes(".")) {
      found.set(k, "var");
    }
  };

  for (const s of groupSteps) {
    const scanExpr = (expr?: string) => {
      if (!expr) return;
      const tree = st.condition_trees?.[expr];
      if (tree) {
        for (const r of references(tree)) addKey(r);
      }
      const tokens = expr.match(/\b(?:Port|IO)\.[A-Za-z0-9_]+|\b[A-Za-z_][A-Za-z0-9_]*(?:\[[0-9]+\])?\.[A-Za-z0-9_]+\b/g);
      for (const tok of tokens || []) addKey(tok);
    };
    const scanStmts = (stmts?: StepStatement[]) => {
      for (const stmt of stmts || []) {
        if (stmt.set) addKey(stmt.set);
        if (stmt.call) {
          const idxPart = stmt.index != null ? `[${stmt.index}]` : "";
          addKey(`${stmt.call}${idxPart}`, "device");
        }
        if (stmt.if) scanExpr(stmt.if);
        if (stmt.do?.length) scanStmts(stmt.do);
      }
    };
    scanExpr(s.wait);
    for (const h of s.when || []) {
      scanExpr(h.if);
      scanStmts(h.do);
    }
    scanStmts(s.do);
    scanStmts(s.then);
  }
  return [...found.entries()].map(([key, kind]) => ({ key, kind }));
}

function inferStepSignalState(
  st: BlueprintStation,
  step: StationStep,
  sigKey: string,
): { state: StationTimingTrackSegment["state"]; text: string } {
  const statements = [...(step.do || []), ...(step.then || [])];
  for (const stmt of statements) {
    if (stmt.set === sigKey) {
      const truthy = stmt.value === true || stmt.value === 1 || stmt.value === "TRUE";
      const falsy = stmt.value === false || stmt.value === 0 || stmt.value === "FALSE";
      if (truthy) return { state: "high", text: "1 (置位)" };
      if (falsy) return { state: "low", text: "0 (复位)" };
      return { state: "active", text: String(stmt.value ?? "赋值") };
    }
    if (stmt.call) {
      const devName = stmt.index != null ? `${stmt.call}[${stmt.index}]` : stmt.call;
      if (sigKey === devName || sigKey.startsWith(`${stmt.call}.`)) {
        return { state: "active", text: actionText(stmt) };
      }
    }
  }
  if (step.wait) {
    const escaped = sigKey.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const negRe = new RegExp(`NOT\\s+${escaped}|${escaped}\\s*=\\s*(FALSE|0)`, "i");
    const posRe = new RegExp(`\\b${escaped}\\b`);
    if (negRe.test(step.wait)) return { state: "low", text: "等待=0" };
    if (posRe.test(step.wait)) return { state: "wait", text: "校验=1" };
  }
  for (const h of step.when || []) {
    if (h.if.includes(sigKey)) return { state: "wait", text: "分支监测" };
  }
  if (sigKey.startsWith("Port.") && st.ports?.[sigKey.slice(5)]?.direction === "out") {
    return { state: "low", text: "保持" };
  }
  return { state: "low", text: "—" };
}

export function buildStationDesignTiming(
  _project: BlueprintProject,
  station: BlueprintStation,
  group: PathGroup,
): StationDesignTiming {
  let cursor = 0;
  const fns = station.flow_nodes || [];
  const steps: StationTimingStep[] = group.steps.map((s, idx) => {
    const afterMs = parseDurationMs(s.after) ?? undefined;
    const nominalMs = stepNominalDurationMs(station, s);
    const owningFlow = fns.find((fn) => s.step >= fn.step_range[0] && s.step <= fn.step_range[1]);
    const isLocked = Boolean(owningFlow && !owningFlow.detached && (owningFlow.locked_steps || []).includes(s.step));
    const zoneOcc = isZoneClearResetStep(s);
    const item: StationTimingStep = {
      step: s.step,
      name: s.name,
      readableName: readable(station, s.name),
      startMs: cursor,
      nominalMs,
      timeoutMs: s.timeout_ms,
      afterMs,
      stableMs: s.stable_ms || (parseDurationMs(s.stable) ?? 0),
      kind: zoneOcc
        ? "interlock"
        : idx === 0 && s.step === station.initial_step && group.steps.length > 1
          ? "idle"
          : isWaitLikeStep(s)
            ? "wait"
            : "action",
      isLocked,
      isZoneOccupied: zoneOcc,
      waitSummary: readable(station, s.wait || (s.after ? `延时 ${s.after}` : s.next != null ? "顺序执行" : "分支/返回")),
    };
    cursor += nominalMs;
    return item;
  });

  const totalMs = Math.max(100, cursor);
  const sigSpecs = collectGroupSignals(station, group.steps);
  const tracks: StationTimingTrack[] = sigSpecs.map(({ key, kind }) => {
    let lastPortState: StationTimingTrackSegment["state"] = "low";
    const segments: StationTimingTrackSegment[] = steps.map((stepTiming, idx) => {
      const stepObj = group.steps[idx];
      const inferred = inferStepSignalState(station, stepObj, key);
      let state = inferred.state;
      let text = inferred.text;
      // Hold Port output latch visually across steps until explicitly reset
      if (kind === "port_out") {
        if (state === "high" || state === "low") {
          if (text !== "保持") lastPortState = state;
          else state = lastPortState;
        }
      }
      return {
        startMs: stepTiming.startMs,
        endMs: stepTiming.startMs + stepTiming.nominalMs,
        state,
        text,
      };
    });
    return {
      key,
      label: labelOf(station, key),
      kind,
      segments,
    };
  });

  return {
    branchTitle: readable(station, group.title),
    branchEntry: group.entry,
    totalMs,
    steps,
    tracks,
  };
}
