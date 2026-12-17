import type {
  BlueprintProject,
  BlueprintStation,
  FlowNodeInstance,
  StationStep,
  StepStatement,
} from "../state/stationWorkspace";
import { actionText, groups, readable, references } from "./deviceModel";
import type { ExitEdit } from "./stepEditor";

export const STATION_PALETTE = [
  "#1d4ed8", // Cobalt
  "#0f766e", // Teal
  "#4338ca", // Indigo
  "#b45309", // Amber
  "#0369a1", // Sky
  "#475569", // Slate
];

export type WorkflowStationOption = {
  station: string;
  name: string;
  color: string;
  services: {
    title: string;
    entryStep: number;
    stepCount: number;
    flowBadge?: string;
  }[];
};

export type WorkflowJobCard = {
  id: string;
  routeId: string;
  index: number;
  title: string;
  subtitle: string;
  orchestratorStation?: string;
  orchestratorStepIds: number[];
  firstStep: number;
  lastStep: number;
  targetStation: string;
  targetStationName: string;
  targetColor: string;
  targetBranchStep?: number;
  flowBadge?: string;
  timeoutMs?: number;
  handshakePorts: string[];
  canDelete: boolean;
};

export type WorkflowRoute = {
  id: string;
  title: string;
  condition?: string;
  orchestratorStation?: string;
  entryStep?: number;
  jobs: WorkflowJobCard[];
};

export type CellWorkflowModel = {
  orchestrator?: BlueprintStation;
  routes: WorkflowRoute[];
  stationColors: Record<string, string>;
  stationOptions: WorkflowStationOption[];
  totalFlowNodes: number;
};

function flowBadgeShort(fn: FlowNodeInstance): string {
  if (fn.detached) return "已拆解";
  if (fn.template.includes("pick")) return `STD-PICK v${fn.version}`;
  if (fn.template.includes("place")) return `STD-PLACE v${fn.version}`;
  return `${fn.template} v${fn.version}`;
}

function collectPortsFromStep(st: BlueprintStation, step: StationStep): string[] {
  const ports = new Set<string>();
  const scanExpr = (expr?: string) => {
    if (!expr) return;
    const tree = st.condition_trees?.[expr];
    if (tree) {
      for (const r of references(tree)) {
        if (r.startsWith("Port.")) ports.add(r.slice(5));
      }
    }
    const matches = expr.match(/\bPort\.([A-Za-z0-9_]+)\b/g);
    for (const m of matches || []) ports.add(m.slice(5));
  };
  const scanStmts = (stmts?: StepStatement[]) => {
    for (const stmt of stmts || []) {
      if (stmt.set?.startsWith("Port.")) ports.add(stmt.set.slice(5));
      if (stmt.if) scanExpr(stmt.if);
      if (stmt.do?.length) scanStmts(stmt.do);
    }
  };
  scanExpr(step.wait);
  for (const h of step.when || []) {
    scanExpr(h.if);
    scanStmts(h.do);
  }
  scanStmts(step.do);
  scanStmts(step.then);
  return [...ports];
}

function resolveTargetForOrchStep(
  project: BlueprintProject,
  orch: BlueprintStation,
  step: StationStep,
): { targetStation?: BlueprintStation; targetPort?: string; ports: string[] } {
  const touched = collectPortsFromStep(orch, step);
  const stMap = new Map(project.stations.map((s) => [s.station, s]));
  const links = Object.values(project.links || {});
  const matchedPorts: string[] = [];

  for (const link of links) {
    const [srcSt, srcPort] = link.source.split(".");
    const [tgtSt, tgtPort] = link.target.split(".");
    if (srcSt === orch.station && touched.includes(srcPort) && tgtSt !== orch.station) {
      matchedPorts.push(`${srcPort}→${tgtSt}.${tgtPort}`);
      const peer = stMap.get(tgtSt);
      if (peer) return { targetStation: peer, targetPort: tgtPort, ports: matchedPorts };
    }
  }
  for (const link of links) {
    const [srcSt, srcPort] = link.source.split(".");
    const [tgtSt, tgtPort] = link.target.split(".");
    if (tgtSt === orch.station && touched.includes(tgtPort) && srcSt !== orch.station) {
      matchedPorts.push(`${srcSt}.${srcPort}→${tgtPort}`);
      const peer = stMap.get(srcSt);
      if (peer) return { targetStation: peer, targetPort: srcPort, ports: matchedPorts };
    }
  }
  return { ports: touched };
}

function isAckResetStep(step: StationStep, prevTargetSid?: string, currTargetSid?: string): boolean {
  if (!prevTargetSid || prevTargetSid !== currTargetSid) return false;
  const name = step.name || "";
  if (/回执撤销|撤销回执|复位握手|握手清零|等待.*清零/.test(name)) return true;
  if (
    step.wait &&
    /\bNOT\s+Port\.\w*(Done|Ack|Complete)/i.test(step.wait) &&
    !(step.do || []).some((d) => d.set && d.value === true)
  ) {
    return true;
  }
  return false;
}

function cleanJobTitle(rawTitle: string, targetStationName: string): string {
  let title = rawTitle.trim();
  if (targetStationName) {
    const escaped = targetStationName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    title = title
      .replace(new RegExp(`^请求\\s*${escaped}\\s*`), "")
      .replace(new RegExp(`^等待\\s*${escaped}\\s*`), "")
      .replace(new RegExp(`^${escaped}\\s*[·:：\\-]?\\s*`), "")
      .trim();
  }
  return title || rawTitle.trim();
}

function matchingBranchEntry(st: BlueprintStation, portName?: string): number | undefined {
  const list = groups(st).filter((g) => !g.special);
  if (portName) {
    const direct = list.find(
      (g) =>
        g.condition?.includes(`Port.${portName}`) ||
        g.steps.some((s) => collectPortsFromStep(st, s).includes(portName)),
    );
    if (direct) return direct.entry;
  }
  const nonEntry = list.find((g) => g.entry !== st.initial_step);
  return nonEntry?.entry ?? st.initial_step ?? st.steps[0]?.step;
}

function matchingFlowBadge(st: BlueprintStation, stepNo?: number): string | undefined {
  const fns = st.flow_nodes || [];
  if (!fns.length) return undefined;
  if (stepNo != null) {
    const exact = fns.find((fn) => stepNo >= fn.step_range[0] && stepNo <= fn.step_range[1]);
    if (exact) return flowBadgeShort(exact);
  }
  return flowBadgeShort(fns[0]);
}

function buildStationColors(stations: BlueprintStation[]): Record<string, string> {
  const sorted = [...stations].sort((a, b) => (a.number ?? 0) - (b.number ?? 0));
  const map: Record<string, string> = {};
  let colorIdx = 0;
  for (const st of sorted) {
    if (st.role === "process") {
      map[st.station] = "#334155";
    } else {
      map[st.station] = STATION_PALETTE[colorIdx % STATION_PALETTE.length];
      colorIdx += 1;
    }
  }
  return map;
}

export function buildCellWorkflowModel(project: BlueprintProject): CellWorkflowModel {
  const stationColors = buildStationColors(project.stations);
  const orch = project.stations.find((s) => s.role === "process");
  const physicalStations = project.stations
    .filter((s) => s.role !== "process")
    .sort((a, b) => (a.number ?? 0) - (b.number ?? 0));

  const stationOptions: WorkflowStationOption[] = physicalStations.map((st) => {
    const branchList = groups(st).filter((g) => !g.special && g.entry !== st.initial_step);
    const services = (branchList.length ? branchList : groups(st).filter((g) => !g.special)).map((g) => ({
      title: readable(st, g.title),
      entryStep: g.entry,
      stepCount: g.steps.length,
      flowBadge: matchingFlowBadge(st, g.entry),
    }));
    return {
      station: st.station,
      name: st.name || st.station,
      color: stationColors[st.station] || STATION_PALETTE[0],
      services,
    };
  });

  const routes: WorkflowRoute[] = [];

  if (orch) {
    const allGroups = groups(orch).filter((g) => !g.special);
    const substantiveGroups = allGroups.filter(
      (g) => g.steps.length >= 2 || (g.priority != null && g.steps.every((s) => !s.when.length)),
    );
    const chosenGroups = substantiveGroups.length ? substantiveGroups : allGroups;

    chosenGroups.forEach((group, routeIdx) => {
      const jobs: WorkflowJobCard[] = [];
      let prevTargetSid: string | undefined;

      for (const step of group.steps) {
        const resolved = resolveTargetForOrchStep(project, orch, step);
        const targetSt = resolved.targetStation || orch;
        const targetSid = targetSt.station;

        if (jobs.length > 0 && isAckResetStep(step, prevTargetSid, targetSid)) {
          const lastJob = jobs[jobs.length - 1];
          lastJob.orchestratorStepIds.push(step.step);
          lastJob.lastStep = step.step;
          if (!lastJob.timeoutMs && step.timeout_ms) lastJob.timeoutMs = step.timeout_ms;
          continue;
        }

        const targetName = targetSt.name || targetSid;
        const rawTitle = readable(orch, step.name);
        const title = cleanJobTitle(rawTitle, targetName);
        const targetStep =
          targetSt.station === orch.station
            ? step.step
            : matchingBranchEntry(targetSt, resolved.targetPort);
        const subtitle = step.wait
          ? `等待：${readable(orch, step.wait)}`
          : (step.do || []).length
            ? readable(orch, (step.do || []).map(actionText).join("；"))
            : "顺序执行";

        const badge =
          targetSt.station !== orch.station &&
          (targetSt.flow_nodes || []).length > 0 &&
          /放回|放料|取料|取工具/.test(rawTitle)
            ? matchingFlowBadge(targetSt, targetStep)
            : undefined;

        jobs.push({
          id: `route-${routeIdx}:step-${step.step}`,
          routeId: `route-${routeIdx}`,
          index: jobs.length,
          title,
          subtitle,
          orchestratorStation: orch.station,
          orchestratorStepIds: [step.step],
          firstStep: step.step,
          lastStep: step.step,
          targetStation: targetSid,
          targetStationName: targetName,
          targetColor: stationColors[targetSid] || STATION_PALETTE[0],
          targetBranchStep: targetStep,
          flowBadge: badge,
          timeoutMs: step.timeout_ms,
          handshakePorts: resolved.ports,
          canDelete: true,
        });
        prevTargetSid = targetSid;
      }

      const routeTitle =
        chosenGroups.length > 1
          ? `路线 ${routeIdx + 1} · ${readable(orch, group.title).slice(0, 16)}`
          : readable(orch, group.title);

      routes.push({
        id: `route-${routeIdx}`,
        title: routeTitle,
        condition: group.condition ? readable(orch, group.condition) : undefined,
        orchestratorStation: orch.station,
        entryStep: group.entry,
        jobs,
      });
    });
  } else {
    const jobs: WorkflowJobCard[] = [];
    for (const st of physicalStations) {
      const fns = st.flow_nodes || [];
      if (fns.length) {
        for (const fn of fns) {
          jobs.push({
            id: `p2p:${st.station}:${fn.id}`,
            routeId: "route-0",
            index: jobs.length,
            title: fn.label || flowBadgeShort(fn),
            subtitle: `步 ${fn.step_range[0]}–${fn.step_range[1]}${fn.peer_station ? ` · 对接 ${fn.peer_station}` : ""}`,
            orchestratorStepIds: [],
            firstStep: fn.step_range[0],
            lastStep: fn.step_range[1],
            targetStation: st.station,
            targetStationName: st.name || st.station,
            targetColor: stationColors[st.station] || STATION_PALETTE[0],
            targetBranchStep: fn.step_range[0],
            flowBadge: flowBadgeShort(fn),
            handshakePorts: [],
            canDelete: false,
          });
        }
      } else {
        const g = groups(st).filter((item) => !item.special)[0];
        jobs.push({
          id: `p2p:${st.station}`,
          routeId: "route-0",
          index: jobs.length,
          title: readable(st, g?.title || st.name || st.station),
          subtitle: `${st.steps.length} 个内部步骤`,
          orchestratorStepIds: [],
          firstStep: g?.entry ?? 0,
          lastStep: g?.steps.at(-1)?.step ?? 0,
          targetStation: st.station,
          targetStationName: st.name || st.station,
          targetColor: stationColors[st.station] || STATION_PALETTE[0],
          targetBranchStep: g?.entry ?? st.initial_step ?? 0,
          handshakePorts: [],
          canDelete: false,
        });
      }
    }
    if (jobs.length) {
      routes.push({
        id: "route-0",
        title: "主工艺作业流转",
        jobs,
      });
    }
  }

  return {
    orchestrator: orch,
    routes,
    stationColors,
    stationOptions,
    totalFlowNodes: project.stations.reduce((acc, st) => acc + (st.flow_nodes?.length || 0), 0),
  };
}

export function pickNextStepNumber(station: BlueprintStation, afterStep?: number | null): number {
  const used = new Set(station.steps.map((s) => s.step));
  if (afterStep != null) {
    const prior = station.steps.find((s) => s.step === afterStep);
    if (prior?.next != null && prior.next > afterStep + 1) {
      const mid = Math.floor((afterStep + prior.next) / 2);
      if (!used.has(mid) && mid !== 999) return mid;
    }
    for (let cand = afterStep + 1; cand < afterStep + 50; cand += 1) {
      if (!used.has(cand) && cand !== 999) return cand;
    }
  }
  const normalSteps = station.steps.map((s) => s.step).filter((n) => n < 900);
  const maxStep = normalSteps.length ? Math.max(...normalSteps) : 0;
  let candidate = Math.ceil((maxStep + 1) / 10) * 10;
  if (candidate <= maxStep) candidate = maxStep + 10;
  while (used.has(candidate) || candidate === 999) candidate += 1;
  return candidate;
}

export function buildJobSwapEdits(
  orch: BlueprintStation,
  routeJobs: WorkflowJobCard[],
  indexA: number,
  indexB: number,
): ExitEdit[] | null {
  const lo = Math.min(indexA, indexB);
  const hi = Math.max(indexA, indexB);
  if (hi !== lo + 1 || lo < 0 || hi >= routeJobs.length) return null;
  const jobA = routeJobs[lo];
  const jobB = routeJobs[hi];
  const byStep = new Map(orch.steps.map((s) => [s.step, s]));

  const aLast = byStep.get(jobA.lastStep);
  const bLast = byStep.get(jobB.lastStep);
  if (!aLast || !bLast) return null;
  if (aLast.next !== jobB.firstStep) return null;
  if (bLast.next == null) return null;

  const predecessors = orch.steps.filter((s) => s.next === jobA.firstStep);
  if (predecessors.length !== 1) return null;
  const pred = predecessors[0];

  return [
    { step: pred.step, next: jobB.firstStep },
    { step: jobB.lastStep, next: jobA.firstStep },
    { step: jobA.lastStep, next: bLast.next },
  ];
}

export function computeStationFlowLayout(
  station: BlueprintStation,
  visibleNodeIds: Set<string>,
  hiddenToFlowGroup: Map<number, string>,
  hiddenToSubflow: Map<number, string>,
): Map<string, { x: number; y: number }> {
  const positions = new Map<string, { x: number; y: number }>();
  const resolveId = (stepNo: number): string | null => {
    const fg = hiddenToFlowGroup.get(stepNo);
    if (fg && visibleNodeIds.has(fg)) return fg;
    const sf = hiddenToSubflow.get(stepNo);
    if (sf && visibleNodeIds.has(sf)) return sf;
    const sid = `step:${stepNo}`;
    return visibleNodeIds.has(sid) ? sid : null;
  };

  const COL_GAP = 340;
  const ROW_GAP = 275;
  const TOP_Y = 32;

  const allGroups = groups(station);
  const initialStep = station.initial_step ?? station.steps[0]?.step;
  const entryStepObj = initialStep != null ? station.steps.find((s) => s.step === initialStep) : undefined;
  const entryExtraH = entryStepObj ? Math.max(0, entryStepObj.when.length - 1) * 32 + (entryStepObj.do.length ? 30 : 0) : 0;
  const BRANCH_START_Y = TOP_Y + 260 + entryExtraH;
  const entryId = initialStep != null ? resolveId(initialStep) : null;

  const normalBranches = allGroups.filter((g) => !g.special && !(g.entry === initialStep && g.steps.length === 1));
  const specialBranches = allGroups.filter((g) => g.special);

  const columns: string[][] = [];
  const placed = new Set<string>();

  if (entryId) placed.add(entryId);

  for (const g of normalBranches) {
    const col: string[] = [];
    for (const s of g.steps) {
      const nid = resolveId(s.step);
      if (!nid || placed.has(nid)) continue;
      placed.add(nid);
      col.push(nid);
    }
    if (col.length) columns.push(col);
  }

  const colCount = Math.max(1, columns.length);
  const startX = 60;
  if (entryId) {
    const centerX = startX + ((colCount - 1) * COL_GAP) / 2;
    positions.set(entryId, { x: centerX, y: TOP_Y });
  }

  columns.forEach((col, colIdx) => {
    const x = startX + colIdx * COL_GAP;
    col.forEach((nid, rowIdx) => {
      positions.set(nid, { x, y: BRANCH_START_Y + rowIdx * ROW_GAP });
    });
  });

  const faultX = startX + colCount * COL_GAP + 20;
  let faultRow = 0;
  for (const g of specialBranches) {
    for (const s of g.steps) {
      const nid = resolveId(s.step);
      if (!nid || placed.has(nid)) continue;
      placed.add(nid);
      positions.set(nid, { x: faultX, y: BRANCH_START_Y + faultRow * ROW_GAP });
      faultRow += 1;
    }
  }

  let orphanIdx = 0;
  const maxRows = Math.max(1, ...columns.map((c) => c.length));
  for (const nid of visibleNodeIds) {
    if (placed.has(nid)) continue;
    placed.add(nid);
    positions.set(nid, {
      x: startX + (orphanIdx % Math.max(2, colCount)) * COL_GAP,
      y: BRANCH_START_Y + (maxRows + Math.floor(orphanIdx / Math.max(2, colCount))) * ROW_GAP,
    });
    orphanIdx += 1;
  }

  return positions;
}
