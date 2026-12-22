import { useEffect, useMemo, useRef, useState } from "react";
import { CoordinationCard,CoordinationIntake } from "./Coordination";
import { DeviceAnalysis, WaitingPaths } from "./DeviceAnalysis";
import { MiniTimingBar } from "./CellTimingView";
import { pickNextStepNumber } from "./cellWorkflowModel";
import { groups, readable, type Frame } from "./deviceModel";
import { type Connection } from "@xyflow/react";
import { GATEWAY_BASE, GatewayError, requestPlc } from "../lib/plcGateway";
import type { CanvasStateData } from "../canvas/types";
import type { TiaImportFile } from "../state/tiaXmlImport";
import {
  STATION_API,
  ackAssumptions,
  analyzeBlueprint,
  applyHostComm,
  applyIoBindings,
  autoBindIo,
  blueprintApi,
  deleteDocument,
  describeAutoBinding,
  documentParseSummary,
  fetchLlmStatus,
  generateBlueprint,
  getIntakeSession,
  getIoBindings,
  listDocuments,
  parseGatewayDetail,
  postIntakeTurn,
  resetIntakeSession,
  uploadDocument,
  type BlueprintAnalysis,
  type BlueprintConversation,
  type BlueprintDiagnostic,
  type BlueprintGenerateResult,
  type BlueprintProject,
  type BlueprintProposal,
  type BlueprintRecord,
  type BlueprintStation,
  type BlueprintView,
  type ClarifyCandidate,
  type ClarifyPayload,
  type ConfirmPlanPayload,
  type DocKind,
  type DocumentListPayload,
  type GraphDiffSummary,
  type HostCommItem,
  type ImportedObjectState,
  type IntakeSession,
  type IoBindingView,
  type LlmStatus,
  type ProjectDocument,
  type StationLink,
  type Version,
} from "../state/stationWorkspace";
import {
  BlueprintCanvas,
  interfaceLogicSteps,
  interfaceLogicSummary,
  stationRoleLabel,
} from "./BlueprintCanvas";
import { BlueprintChatDock, formatConversationScope } from "./BlueprintChatDock";
import { type ExtendedNativeJob } from "./BlueprintDeliveryPanel";
import { BlueprintImportModal, type ImportableProjectItem } from "./BlueprintImportModal";
import {
  type ReplayComparePayload,
  type ReplayProviderRef,
} from "./BlueprintReplayPanel";
import { BlueprintRuntimePanel } from "./BlueprintRuntimePanel";
import { BlueprintStepBinding, type BindingSubTab } from "./BlueprintStepBinding";
import { BlueprintStepDelivery, type DeliverySubTab } from "./BlueprintStepDelivery";
import { BlueprintInstanceEditor } from "./BlueprintInstanceEditor";
import { BlueprintStepEditor } from "./BlueprintStepEditor";
import { FlowNodeTuner } from "./FlowNodeTuner";
import { FlowTemplateModal } from "./FlowTemplateModal";
import type { ExitEdit } from "./stepEditor";
import { appendExample, BlueprintStepIntake, CRAFT_PRESETS } from "./BlueprintStepIntake";
import { useRuntimeDebug } from "../state/useRuntimeDebug";
import "./blueprint-workspace.css";
import { ProjectIllustration } from "./BlueprintAssistant";
import { explainStations, stationLookup } from "./stationLabels";
import {
  WorkspaceRightDock,
  resolveStepDockOpen,
  type DockStepId,
  type DockTabId,
  type DockTabItem,
} from "./WorkspaceRightDock";
import { WorkspaceNavTree, resolveDefaultNavOpen } from "./WorkspaceNavTree";
import { WorkspaceOverview } from "./WorkspaceOverview";
import "./blueprint-polish.css";
import "./cell-views.css";

interface Props {
  /** 打开首页时预填进「工艺描述」的一句话。 */
  initialPrompt?: string;
}

export interface ProjectListItem {
  id: string;
  name: string;
  source: string;
  spec_hash: string;
  updated_at?: number;
}

export type GatewayDiagnostic = BlueprintDiagnostic & {
  severity?: "error" | "warning" | "info" | string;
  code?: string;
};

export type ExtendedBlueprintView = BlueprintView;
export type ExtendedBlueprintProject = BlueprintProject;
export type ExtendedBlueprintRecord = BlueprintRecord;
export type ExtendedBlueprintConversation = BlueprintConversation & {
  closed?: boolean;
};

export type ExtendedBlueprintProposal = BlueprintProposal & {
  diagnostics?: GatewayDiagnostic[];
  changes?: { field: string; label?: string; before: unknown; after: unknown }[];
  preview: BlueprintProposal["preview"] & {
    diagnostics?: GatewayDiagnostic[];
    touched_stations?: string[];
    external_references?: string[];
  };
};

export type { ClarifyCandidate, GraphDiffSummary, ImportedObjectState };

export type ConflictState = {
  state: "conflict";
  base_hash: string;
  current_hash: string;
  current_diff: string;
  proposal_id: string;
  warnings?: string[];
  collisions?: string[];
};

type StepId = DockStepId;

const LAST_PROJECT = "af-blueprint-last-project";
const DOCK_PREF_KEY = "af-blueprint-dock-open";
const NAV_PREF_KEY = "af-blueprint-nav-open";

/** 删除项目没有撤销：第一次点只是记住要删哪个（按钮变成确认），再点一次才真删 */
export function deleteClick(
  armed: string | null,
  projectId: string,
): { armed: string | null; remove: string | null } {
  return armed === projectId ? { armed: null, remove: projectId } : { armed: projectId, remove: null };
}

/** 计算“+ 添加元件”的目标物理工位、调度节点门禁与全局编号查重 */
export function resolveQuickAddState(
  stations: BlueprintStation[],
  view: { level?: string; station?: string | null },
  selectedStation: string,
  candidateDeviceId: string,
  deviceIndex?: Record<string, unknown> | null,
): {
  physicalStations: BlueprintStation[];
  inProcessStation: boolean;
  resolvedTarget: string;
  duplicateId: boolean;
  trimmedId: string;
} {
  const physicalStations = stations.filter((st) => st.role !== "process");
  const current = view.level === "station" && view.station
    ? stations.find((st) => st.station === view.station)
    : undefined;
  const inProcessStation = view.level === "station" && current?.role === "process";
  const resolvedTarget =
    view.level === "station" && view.station
      ? view.station
      : (selectedStation && physicalStations.some((st) => st.station === selectedStation)
          ? selectedStation
          : physicalStations[0]?.station || "");
  const trimmedId = candidateDeviceId.trim();
  const duplicateId = Boolean(
    trimmedId &&
      Object.keys(deviceIndex || {}).some((k) => k.toLowerCase() === trimmedId.toLowerCase()),
  );
  return { physicalStations, inProcessStation, resolvedTarget, duplicateId, trimmedId };
}
const short = (value?: string) => (value ? value.slice(0, 12) : "空白");

const api = <T,>(path: string, body?: unknown, method = "POST") =>
  requestPlc<T>(
    `${STATION_API}${path}`,
    body === undefined
      ? undefined
      : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
  );

/** 解析网关错误（优先使用 stationWorkspace.parseGatewayDetail，缺省时兜底本地解析）。 */
export function localParseGatewayDetail(err: unknown): GatewayDiagnostic[] {
  if (err instanceof GatewayError) {
    const body = err.body as { detail?: unknown; error?: unknown } | null | undefined;
    const rawDetail = body?.detail ?? body?.error;
    if (Array.isArray(rawDetail)) {
      return rawDetail.map((item) => {
        if (typeof item === "string") return { message: item, severity: "error" };
        const obj = item as Record<string, unknown>;
        return {
          message: String(obj.message ?? obj.msg ?? obj.detail ?? err.message),
          station: typeof obj.station === "string" ? obj.station : undefined,
          step: typeof obj.step === "number" ? obj.step : undefined,
          port: typeof obj.port === "string" ? obj.port : undefined,
          link_id: typeof obj.link_id === "string" ? obj.link_id : undefined,
          severity: typeof obj.severity === "string" ? obj.severity : "error",
          code: typeof obj.code === "string" ? obj.code : undefined,
        };
      });
    }
    if (rawDetail && typeof rawDetail === "object") {
      const obj = rawDetail as Record<string, unknown>;
      if (Array.isArray(obj.diagnostics)) {
        return (obj.diagnostics as Record<string, unknown>[]).map((d) => ({
          message: String(d.message ?? err.message),
          station: typeof d.station === "string" ? d.station : undefined,
          step: typeof d.step === "number" ? d.step : undefined,
          port: typeof d.port === "string" ? d.port : undefined,
          link_id: typeof d.link_id === "string" ? d.link_id : undefined,
          severity: typeof d.severity === "string" ? d.severity : "error",
        }));
      }
      if (typeof obj.message === "string" || typeof obj.station === "string") {
        return [
          {
            message: String(obj.message ?? err.message),
            station: typeof obj.station === "string" ? obj.station : undefined,
            step: typeof obj.step === "number" ? obj.step : undefined,
            port: typeof obj.port === "string" ? obj.port : undefined,
            link_id: typeof obj.link_id === "string" ? obj.link_id : undefined,
            severity: "error",
          },
        ];
      }
    }
    return [{ message: err.message, severity: "error" }];
  }
  const message = err instanceof Error ? err.message : String(err);
  return message ? [{ message, severity: "error" }] : [];
}

function parseGatewayDetailSafe(err: unknown): GatewayDiagnostic[] {
  const parsed = parseGatewayDetail(err);
  if (parsed.diagnostics.length > 0) return parsed.diagnostics;
  if (parsed.message) return [{ message: parsed.message, severity: "error" }];
  return localParseGatewayDetail(err);
}

/** 区分已恢复可执行对象与未恢复待确认对象（P-01 / AC-01）。 */
export function deriveObjectStates(record: ExtendedBlueprintRecord): {
  restored: ImportedObjectState[];
  pending: ImportedObjectState[];
} {
  const explicit = record.object_states;
  const executableStations = new Set((record.project?.stations || []).map((s) => s.station));
  const items: ImportedObjectState[] =
    explicit && explicit.length > 0
      ? explicit
      : (record.imported_objects || []).map((name) => {
          const isRestored = executableStations.has(name);
          return {
            id: name,
            name,
            kind: isRestored ? "station" : "tia_block",
            restored: isRestored,
            editable: isRestored,
          };
        });

  const restored: ImportedObjectState[] = [];
  const pending: ImportedObjectState[] = [];
  for (const item of items) {
    const isRestored =
      item.restored || executableStations.has(item.id) || executableStations.has(item.name);
    if (isRestored) restored.push(item);
    else pending.push(item);
  }
  return { restored, pending };
}

/** 根据受影响工站只展开相关折叠区域，保留无关区域折叠（G-02 / G-05）。 */
export function expandCollapsedForStations(
  collapsed: string[] | undefined,
  stations: BlueprintStation[],
  targetStations: ReadonlySet<string>,
  targetSequences: ReadonlySet<string> = new Set(),
): string[] {
  const current = collapsed || [];
  if (!current.length) return [];
  const regionsToExpand = new Set<string>();
  for (const station of stations) {
    if (targetStations.has(station.station) && station.region) {
      regionsToExpand.add(station.region);
    }
  }
  return current.filter((key) => !regionsToExpand.has(key) && !targetSequences.has(key));
}

/** 从提案提取受影响工站并选择性展开相关折叠区域与子流程（N-03 / G-05）。 */
export function expandCollapsedForProposal(
  view: ExtendedBlueprintView,
  project: BlueprintProject,
  proposal: ExtendedBlueprintProposal,
  baseFiles: Record<string, string>,
): string[] {
  const touchedStations = new Set<string>(proposal.graph_diff?.touched_stations || []);
  const touchedSeqs = new Set<string>();
  const opStation = proposal.operation?.station;
  if (typeof opStation === "string" && opStation && proposal.operation?.kind!=="reserve_position") touchedStations.add(opStation);

  const previewTouched = proposal.preview?.touched_stations;
  if (Array.isArray(previewTouched)) {
    for (const s of previewTouched) touchedStations.add(s);
  }

  for (const file of new Set([...Object.keys(baseFiles), ...Object.keys(proposal.files || {})])) {
    if ((baseFiles[file] || "") !== (proposal.files?.[file] || "")) {
      const match = /^stations\/([A-Za-z0-9_-]+)\.yaml$/i.exec(file);
      if (match) touchedStations.add(match[1]);
    }
  }

  const targetStep =
    typeof proposal.operation?.step === "number" ? proposal.operation.step : undefined;
  if (typeof opStation === "string" && targetStep !== undefined) {
    const st = project.stations.find((item) => item.station === opStation);
    if (st) {
      for (const [seqName, start] of Object.entries(st.sequences || {})) {
        if (targetStep >= start && targetStep < start + 20) {
          touchedSeqs.add(`${opStation}:${seqName}`);
        }
      }
    }
  }

  return expandCollapsedForStations(
    view.collapsed,
    project.stations,
    touchedStations,
    touchedSeqs,
  );
}

/** 检测冲突版本间重叠变更的文件与步骤警告（P-03）。 */
export function detectConflictCollisions(
  currentDiff: string,
  proposalDiff: string,
  explicitWarnings: string[] = [],
): string[] {
  const warnings = [...explicitWarnings];
  const touchedFiles = (diff: string) =>
    new Set(
      Array.from(diff.matchAll(/^(?:---|\+\+\+)\s+[ab]\/(.+)$/gm)).map((m) => m[1].trim()),
    );
  const aFiles = touchedFiles(currentDiff);
  const bFiles = touchedFiles(proposalDiff);
  for (const file of aFiles) {
    if (bFiles.has(file)) {
      warnings.push(`文件 ${file} 在已保存版本与本对话旧草案中均有修改`);
    }
  }
  return Array.from(new Set(warnings));
}

/** 构造定位到诊断或关系目标的视图状态。 */
export function focusDiagnosticView(
  view: ExtendedBlueprintView,
  project: BlueprintProject,
  target: { station?: string; step?: number; port?: string; link_id?: string },
): ExtendedBlueprintView {
  const targetSet = new Set<string>(target.station ? [target.station] : []);
  const collapsed = expandCollapsedForStations(view.collapsed, project.stations, targetSet);
  if (target.station && target.step !== undefined) {
    return {
      ...view,
      level: "station",
      station: target.station,
      selected_step: target.step,
      selected_station: target.station,
      selected_port: target.port,
      selected_link: target.link_id,
      collapsed,
    };
  }
  return {
    ...view,
    level: "project",
    station: undefined,
    selected_step: undefined,
    selected_station: target.station,
    selected_port: target.port,
    selected_link: target.link_id,
    collapsed,
  };
}

/**
 * 总图上选中的可执行工站。选中后工具栏直接给出「进入工站」：
 * 节点上的「进入步序」会跟着画布缩放变小，不能是唯一的入口。
 */
export function enterableStation(
  view: ExtendedBlueprintView,
  project: BlueprintProject,
): string | undefined {
  if (view.level === "station") return undefined;
  const id = view.selected_station;
  return id && project.stations.some(station => station.station === id) ? id : undefined;
}

function sourceLabel(source: string): string {
  if (source === "kuka") return "KUKA AF 示例";
  if (source === "yaml") return "YAML 规格导入";
  if (source === "tia") return "TIA / XML 工程";
  return "AF V3.0 工程";
}

/** 蓝图生成结果里和 IO 绑定有关的那半句：绑了多少、其中 AI 语义几个、还剩几个要人来定。 */
export function generationBindingSummary(res: BlueprintGenerateResult): string {
  const bound = res.auto_bound_io?.length ?? 0;
  if (!bound) return "";
  const ai = res.auto_binding?.applied?.filter((item) => item.method === "ai").length ?? 0;
  const left = res.binding_view?.summary.pending ?? 0;
  return (
    `自动绑定 ${bound} 个 IO 点位` +
    (ai ? `（其中 AI 语义 ${ai} 个）` : "") +
    (left ? `，还有 ${left} 个待人工绑定` : "")
  );
}

/** 自动绑定之后还剩多少没绑：有绑定视图就按它报，没有就不提。 */
function pendingBindingText(result: { binding_view?: { summary: { pending: number } } | null }): string {
  const left = result.binding_view?.summary?.pending;
  return left ? `，还剩 ${left} 个待绑定` : "";
}

export function BlueprintWorkspace({ initialPrompt = "" }: Props) {
  const [projects, setProjects] = useState<ProjectListItem[]>([]);
  const [importable, setImportable] = useState<ImportableProjectItem[]>([]);
  const [project, setProject] = useState<ExtendedBlueprintRecord | null>(null);
  const [conversations, setConversations] = useState<ExtendedBlueprintConversation[]>([]);
  const [conversation, setConversation] = useState<ExtendedBlueprintConversation | null>(null);
  const [proposal, setProposal] = useState<ExtendedBlueprintProposal | null>(null);
  const [view, setView] = useState<ExtendedBlueprintView>({ level: "project" });
  const [viewHistory, setViewHistory] = useState<ExtendedBlueprintView[]>([]);
  const [savedProjectView, setSavedProjectView] = useState<ExtendedBlueprintView | null>(null);
  const [originView, setOriginView] = useState<ExtendedBlueprintView | null>(null);

  // Home creation state
  const [newName, setNewName] = useState("");
  const [firstPrompt, setFirstPrompt] = useState(initialPrompt);
  const [projectFilter, setProjectFilter] = useState("");
  const [renamingProjectId, setRenamingProjectId] = useState<string | null>(null);
  const [renamingProjectName, setRenamingProjectName] = useState("");
  // 最近项目里正在等待“再点一次确认删除”的项目
  const [deleteArmedId, setDeleteArmedId] = useState<string | null>(null);
  const [importModalOpen, setImportModalOpen] = useState(false);

  // 5-step workbench navigation, left tree, right dock & version history drawer
  const [activeStep, setActiveStep] = useState<StepId>("intake");
  const [bindingSubTab, setBindingSubTab] = useState<BindingSubTab>("io");
  const [deliverySubTab, setDeliverySubTab] = useState<DeliverySubTab>("native");
  const [navOpen, setNavOpen] = useState<boolean>(() => {
    try {
      const raw = localStorage.getItem(NAV_PREF_KEY);
      const saved = raw === null ? null : raw === "true";
      const width = typeof window !== "undefined" ? window.innerWidth : 1440;
      return resolveDefaultNavOpen(width, saved);
    } catch {
      return true;
    }
  });
  const [versionDrawerOpen, setVersionDrawerOpen] = useState(false);
  const [blueprintChatPref, setBlueprintChatPref] = useState<boolean>(() => {
    try {
      return localStorage.getItem(DOCK_PREF_KEY) !== "false";
    } catch {
      return true;
    }
  });
  const [dockOpen, setDockOpen] = useState<boolean>(true);
  const [dockTab, setDockTab] = useState<DockTabId>("chat");
  const [showRelations, setShowRelations] = useState(false);
  const [showQuickAdd, setShowQuickAdd] = useState(false);
  const [showTargetConfig, setShowTargetConfig] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  const [flowModalOpen, setFlowModalOpen] = useState(false);
  const [flowModalDefaults, setFlowModalDefaults] = useState<{
    mode?: "attach_existing" | "pair" | "attach_hand" | "station_only";
    targetStation?: string;
    nodeName?: string;
  } | null>(null);
  const [autoApplyFlowTemplates, setAutoApplyFlowTemplates] = useState(true);
  const [tunerNodeId, setTunerNodeId] = useState<string>("");
  const [editorMode, setEditorMode] = useState<"flow" | "raw">("flow");
  // 站内选中一步可进入右侧「步骤编辑」Tab
  const [stepEditorCollapsed, setStepEditorCollapsed] = useState(true);
  const [showSource, setShowSource] = useState(false);

  // Step 1 Intake + Documents state
  const [intakePrompt, setIntakePrompt] = useState(initialPrompt);
  const [intakeAnswers, setIntakeAnswers] = useState<Record<string, string>>({});
  const [intakeAnalysis, setIntakeAnalysis] = useState<BlueprintAnalysis | null>(null);
  const [intakeSession, setIntakeSession] = useState<IntakeSession | null>(null);
  const [llmStatus, setLlmStatus] = useState<LlmStatus | null>(null);
  const [llmGuideOpen, setLlmGuideOpen] = useState(false);
  const [documents, setDocuments] = useState<ProjectDocument[]>([]);
  const [facts, setFacts] = useState<DocumentListPayload["facts"] | null>(null);

  // Step 2 NL refinement state
  const [prompt, setPrompt] = useState("");
  const [addDevPrompt, setAddDevPrompt] = useState("");
  const [addDevStation, setAddDevStation] = useState("");
  const [addDevId, setAddDevId] = useState("");
  const [addDevLocation, setAddDevLocation] = useState("");

  // Step 3 IO & Host Binding state
  const [bindingView, setBindingView] = useState<IoBindingView | null>(null);

  // Conversations & Conflicts
  const [showClosedConversations, setShowClosedConversations] = useState(false);

  const [error, setError] = useState("");
  const [diagnostics, setDiagnostics] = useState<GatewayDiagnostic[]>([]);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [rebasedFrom, setRebasedFrom] = useState<{
    proposal_id?: string;
    base_hash?: string;
    candidate_hash?: string;
    diff?: string;
  } | null>(null);
  const [rebaseReviewed, setRebaseReviewed] = useState(false);
  const [candidatesByChat, setCandidatesByChat] = useState<Record<string, ClarifyCandidate[]>>({});
  const [clarifyByChat, setClarifyByChat] = useState<Record<string, ClarifyPayload | null>>({});
  const [confirmPlanByChat, setConfirmPlanByChat] = useState<Record<string, ConfirmPlanPayload | null>>({});
  const [pendingUserMessage, setPendingUserMessage] = useState<{ chatId: string; text: string } | null>(null);
  const [pendingIntakeMessage, setPendingIntakeMessage] = useState<string>("");

  const [versions, setVersions] = useState<Version[]>([]);
  const [jobs, setJobs] = useState<ExtendedNativeJob[]>([]);
  const [replays, setReplays] = useState<ReplayComparePayload | null>(null);
  const [resourceAnchor,setResourceAnchor]=useState<import("./ResourceReview").AnalysisAnchor>();
  const [scanIndex, setScanIndex] = useState(0);
  const [relayoutSignal, setRelayoutSignal] = useState(0);
  const [fitSignal, setFitSignal] = useState(0);
  const [stationBranchFilter, setStationBranchFilter] = useState<number | null>(null);
  const [runtimeDebugDrawer, setRuntimeDebugDrawer] = useState(false);
  const [selectedInterface, setSelectedInterface] = useState<string | null>(null);
  const [sourceFile, setSourceFile] = useState("");
  const initialized = useRef(false);
  /** 新插入的步骤应用后自动选中，接着就能编辑它。 */
  const followUpStep = useRef<{ station: string; step: number } | null>(null);

  const graphProject: ExtendedBlueprintProject =
    (proposal?.preview?.project as ExtendedBlueprintProject) ||
    (project?.project as ExtendedBlueprintProject) || {
      name: "",
      title: "",
      profile: {},
      signal_count: 0,
      signals: {},
      stations: [],
    };
  const currentStation = graphProject.stations.find((item) => item.station === view.station);
  const stationText = stationLookup(graphProject.stations);
  const stationNames = new Map(graphProject.stations.map(st => [st.station.toUpperCase(), stationText(st.station)]));
  const explain = (text: string) => explainStations(text, stationNames);
  const currentStep = currentStation?.steps.find((item) => item.step === view.selected_step);

  useEffect(() => {
    if (!moreMenuOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(e.target as Node)) {
        setMoreMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMoreMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [moreMenuOpen]);

  const stationIoStats = useMemo(() => {
    const stats: Record<string, { bound: number; total: number }> = {};
    const rows = bindingView?.rows;
    if (rows && rows.length > 0) {
      for (const st of graphProject.stations) {
        stats[st.station] = { bound: 0, total: 0 };
      }
      for (const row of rows) {
        const matched = graphProject.stations.find(
          (st) =>
            row.station === st.station ||
            row.station === String(st.number) ||
            row.station === st.name ||
            row.signal.startsWith(`${st.station}_`),
        );
        if (!matched) continue;
        stats[matched.station].total += 1;
        if (row.status === "bound") stats[matched.station].bound += 1;
      }
      return stats;
    }
    for (const st of graphProject.stations) {
      const sigs = Object.values(graphProject.signals || {}).filter((s) => s.station === st.number);
      stats[st.station] = {
        total: sigs.length,
        bound: sigs.filter((s) => Boolean((s as { address?: string }).address)).length,
      };
    }
    return stats;
  }, [bindingView?.rows, graphProject.stations, graphProject.signals]);
  const quickPrompts = useMemo(() => {
    if (view.level === "station" && currentStation) {
      const label = stationText(currentStation.station);
      if (currentStep) {
        return [
          `把${label}第 ${currentStep.step} 步超时改为 4000ms`,
          `在${label}第 ${currentStep.step} 步前增加条件判断`,
          `为${label}第 ${currentStep.step} 步补充报警或分支说明`,
        ];
      }
      const fns = currentStation.flow_nodes || [];
      if (fns.some((f) => f.template.includes("pick") || f.template.includes("place"))) {
        return [
          `把${label}抓取稳定延时调整为 150ms`,
          `将${label}末端切换为真空吸盘并开启破真空吹气`,
          `开启${label}接触力超限保护检查`,
        ];
      }
      if (fns.some((f) => f.template.includes("general_work"))) {
        return [
          `把${label}工艺作业时间调整为 1200ms`,
          `开启${label}作业结果合格 (OK) 信号检测`,
          `将${label}异常停机策略改为自动松开夹具`,
        ];
      }
      return [
        `为${label}植入标准取放双流程`,
        `为${label}增加传感器到位检查步骤`,
        `检查${label}全部步骤的超时设置`,
      ];
    }
    return [
      "新增一套标准取放工位与移栽执行器",
      "新增一个视觉检测通用作业工位",
      "检查各工站间握手信号与互锁释放条件",
    ];
  }, [view.level, currentStation, currentStep, graphProject.stations]);
  const analysisHash=proposal?.candidate_hash||project?.spec_hash||"";
  const applicableReplay=replays?.after.spec_hash===analysisHash&&(!replays.after.project_id||replays.after.project_id===project?.project_id)?replays:null;
  const trace = applicableReplay?.after.trace[scanIndex] || null;
  // 调试运行：会话连着时画布显示实时状态；第 ④ 步拖回放进度条时回放证据优先。
  const runtime = useRuntimeDebug(project?.project_id, graphProject.stations.length ? graphProject : null,
    activeStep === "runtime" && Boolean(project?.spec_hash), proposal ? "" : project?.spec_hash);
  const showLive = runtime.connected && runtime.liveScan !== null;
  const liveScan = showLive ? runtime.liveScan : null;
  const [liveBuffer,buffer]=useState<{owner:string;frames:Frame[]}>({owner:"",frames:[]});
  const streamOwner=liveScan&&runtime.snapshot?.verification?.verified?
     [project?.project_id,analysisHash,runtime.snapshot.verification.build?.job_id,runtime.snapshot.session?.endpoint].join("/"):"";
  const liveFrames=streamOwner&&streamOwner===liveBuffer.owner?liveBuffer.frames:[];
  useEffect(()=>{
    if(!streamOwner||!liveScan){buffer(prev=>prev.frames.length?{owner:"",frames:[]}:prev);return}
    buffer(prev=>{
      if(prev.owner!==streamOwner)return {owner:streamOwner,frames:[liveScan]};
      if(prev.frames.at(-1)?.scan===liveScan.scan)return prev;
      return {owner:streamOwner,frames:[...prev.frames.slice(-199),liveScan]};
    });
  },[streamOwner,liveScan]);
  const activeJob = jobs.find((item) => item.state === "running");
  const activeCandidates = conversation ? candidatesByChat[conversation.id] || [] : [];
  const activeClarify = conversation ? clarifyByChat[conversation.id] || null : null;
  const activeConfirmPlan = conversation ? confirmPlanByChat[conversation.id] || null : null;

  async function run(work: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true);
    setError("");
    setDiagnostics([]);
    setNotice("");
    try {
      await work();
    } catch (caught) {
      const parsed = parseGatewayDetailSafe(caught);
      setDiagnostics(parsed);
      setError(parsed[0]?.message || (caught instanceof Error ? caught.message : String(caught)));
    } finally {
      setBusy(false);
    }
  }

  async function list() {
    const [result, existing] = await Promise.all([
      api<{ projects: ProjectListItem[] }>("/projects", undefined, "GET"),
      api<{ projects: ImportableProjectItem[] }>("/projects/importable", undefined, "GET"),
    ]);
    setProjects(result.projects);
    setImportable(existing.projects);
    return result.projects;
  }

  async function refreshDocsAndBindings(projectId: string, useLlm = false) {
    const [docRes, bindRes] = await Promise.all([
      listDocuments(projectId).catch((cause) => {
        setError(cause instanceof Error ? cause.message : "资料清单加载失败，请重新打开项目。");
        return { documents: [], facts: null };
      }),
      getIoBindings(projectId, useLlm).catch(() => null),
    ]);
    setDocuments(docRes.documents || []);
    setFacts(docRes.facts || null);
    setBindingView(bindRes);
  }

  async function latestDraft(
    projectId: string,
    chat: ExtendedBlueprintConversation,
  ): Promise<ExtendedBlueprintProposal | null> {
    for (const id of [...(chat.drafts || [])].reverse()) {
      try {
        const draft = await blueprintApi<ExtendedBlueprintProposal>(
          projectId,
          `/proposals/${chat.id}/${id}`,
        );
        if (draft.state === "draft") return draft;
      } catch {
        // 忽略已清理或不可读草稿
      }
    }
    return null;
  }

  function applyScopeToView(
    scope: BlueprintConversation["scope"],
    baseView: ExtendedBlueprintView,
  ): ExtendedBlueprintView {
    if (!scope || scope === "project") {
      return { ...baseView, level: "project", station: undefined, selected_step: undefined };
    }
    if (typeof scope !== "string") {
      if (scope.station) {
        return {
          ...baseView,
          level: "station",
          station: scope.station,
          selected_station: scope.station,
          selected_step: scope.step,
          selected_link: scope.link_id,
        };
      }
      return {
        ...baseView,
        level: "project",
        station: undefined,
        selected_step: undefined,
        selected_link: scope.link_id,
      };
    }
    const [stationPart, stepPart] = scope.split(":");
    const stepNo = stepPart ? Number(stepPart) : undefined;
    return {
      ...baseView,
      level: "station",
      station: stationPart,
      selected_station: stationPart,
      selected_step: Number.isFinite(stepNo) ? stepNo : undefined,
    };
  }

  function selectStep(nextStep: StepId) {
    setActiveStep(nextStep);
    if (nextStep === "runtime") {
      setDockOpen(true);
      setDockTab("runtime");
    } else {
      setDockTab("chat");
      setDockOpen(resolveStepDockOpen(nextStep, blueprintChatPref));
    }
  }

  function toggleDockOpen() {
    setDockOpen((prev) => {
      const next = !prev;
      if (activeStep === "blueprint") {
        setBlueprintChatPref(next);
        try {
          localStorage.setItem(DOCK_PREF_KEY, String(next));
        } catch {
          // 忽略存储不可用
        }
      }
      return next;
    });
  }

  function toggleNavOpen() {
    setNavOpen((prev) => {
      const next = !prev;
      if (typeof window !== "undefined" && window.innerWidth >= 1440) {
        try {
          localStorage.setItem(NAV_PREF_KEY, String(next));
        } catch {
          // 忽略存储不可用
        }
      }
      return next;
    });
  }

  async function open(projectId: string, preferredStep?: StepId) {
    const [loaded, chats, history, builds, intakeRes, docRes, bindRes] = await Promise.all([
      blueprintApi<ExtendedBlueprintRecord>(projectId),
      blueprintApi<{ conversations: ExtendedBlueprintConversation[] }>(projectId, "/conversations"),
      blueprintApi<{ versions: Version[] }>(projectId, "/versions"),
      blueprintApi<{ jobs: ExtendedNativeJob[] }>(projectId, "/jobs"),
      getIntakeSession(projectId).catch(() => null),
      listDocuments(projectId).catch((cause) => {
        setError(cause instanceof Error ? cause.message : "资料清单加载失败，请重新打开项目。");
        return { documents: [], facts: null };
      }),
      getIoBindings(projectId, false).catch(() => null),
    ]);
    let allChats = chats.conversations;
    if (!allChats.length) {
      const created = await blueprintApi<ExtendedBlueprintConversation>(
        projectId,
        "/conversations",
        "POST",
        { title: "工程对话", scope: "project" },
      );
      allChats = [created];
    }
    if (loaded.llm_status) setLlmStatus(loaded.llm_status);
    // Set the entry view once. Finishing background loads must not undo a user's tab change.
    selectStep(preferredStep || (loaded.spec_hash ? "overview" : "intake"));
    if(project?.project_id!==projectId){
      setStepEditorCollapsed(true);
      setShowRelations(false);
      setShowQuickAdd(false);
      setShowTargetConfig(false);
      setShowSource(false);
      setBindingSubTab("io");
      setDeliverySubTab("native");
      setVersionDrawerOpen(false);
    }
    setDocuments(docRes.documents || []);
    setFacts(docRes.facts || null);
    setBindingView(bindRes);
    setProject(loaded);
    setConversations(allChats);
    setVersions(history.versions);
    setJobs(builds.jobs);
    setClarifyByChat(Object.fromEntries(allChats.map(chat => [
      chat.id, chat.capacity_review?.review?.base_hash === loaded.spec_hash ? chat.capacity_review : null,
    ])));
    setPrompt("");
    setIntakePrompt(sessionStorage.getItem(`bp-intake-draft-${projectId}`) || "");
    setIntakeAnswers({});
    setProjectFilter("");
    setConfirmPlanByChat({});
    if (intakeRes) {
      setIntakeSession(intakeRes.session);
      setLlmStatus(intakeRes.llm_status);
      setIntakeAnalysis(intakeRes.session.preview_analysis || null);
    } else {
      setIntakeSession(null);
      setIntakeAnalysis(null);
    }
    const savedChat = sessionStorage.getItem(`af-blueprint-chat-${projectId}`);
    const active =
      allChats.find((item) => item.id === savedChat && !item.closed && item.status !== "closed") ||
      allChats.find((item) => !item.closed && item.status !== "closed") ||
      allChats[0];
    setConversation(active);
    const initialView: ExtendedBlueprintView = { level: "project", ...loaded.view };
    setView(initialView);
    setSavedProjectView(initialView.level === "project" ? initialView : null);
    setViewHistory([]);
    setOriginView(null);
    setProposal(null);
    setConflict(null);
    setRebasedFrom(null);
    setRebaseReviewed(false);
    setReplays(null);
    setResourceAnchor(undefined);
    setScanIndex(0);
    setDiagnostics([]);
    setSelectedInterface(null);
    localStorage.setItem(LAST_PROJECT, projectId);
    const restoredDraft = await latestDraft(projectId, active);
    setProposal(restoredDraft);
    const validCandidates = (active.candidates || []).filter(
      (c): c is ClarifyCandidate => Boolean(c && typeof c === "object" && typeof c.station === "string" && c.station.trim()),
    );
    if (validCandidates.length) {
      setCandidatesByChat((prev) => ({ ...prev, [active.id]: validCandidates }));
    } else if (!restoredDraft && active.messages?.length) {
      const lastMsg = active.messages[active.messages.length - 1] as ExtendedBlueprintConversation["messages"][number] & {
        kind?: string;
        understood_summary?: string;
        questions?: string[];
        unmapped_clauses?: string[];
        candidates?: ClarifyCandidate[];
      };
      if (lastMsg?.role === "assistant" && lastMsg.kind === "clarify") {
        const msgCandidates = (lastMsg.candidates || []).filter(
          (c): c is ClarifyCandidate => Boolean(c && typeof c === "object" && typeof c.station === "string" && c.station.trim()),
        );
        if (msgCandidates.length) {
          setCandidatesByChat((prev) => ({ ...prev, [active.id]: msgCandidates }));
        }
        setClarifyByChat((prev) => ({
          ...prev,
          [active.id]: prev[active.id] || {
            kind: "clarify",
            message: lastMsg.text,
            understood_summary: lastMsg.understood_summary,
            questions: lastMsg.questions,
            unmapped_clauses: lastMsg.unmapped_clauses,
            candidates: msgCandidates,
          },
        }));
      }
    }
    return { loaded, active };
  }

  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    void (async () => {
      try {
        const [items, llm] = await Promise.all([list(), fetchLlmStatus().catch(() => null)]);
        if (llm) setLlmStatus(llm);
        const remembered = localStorage.getItem(LAST_PROJECT);
        if (remembered && items.some((item) => item.id === remembered)) {
          await open(remembered);
        }
      } catch (caught) {
        setError(String(caught));
      }
    })();
  }, []);

  useEffect(() => {
    setStationBranchFilter(null);
  }, [view.station, project?.project_id]);

  useEffect(() => {
    if (!project) return;
    const timer = window.setTimeout(() => {
      void blueprintApi(project.project_id, "/view", "PUT", { view }).catch(() => null);
    }, 450);
    return () => window.clearTimeout(timer);
  }, [project?.project_id, view]);

  useEffect(() => {
    if (!project || !activeJob) return;
    const timer = window.setInterval(() => {
      void blueprintApi<ExtendedNativeJob>(
        project.project_id,
        `/native/${activeJob.job_id}`,
      ).then((job) =>
        setJobs((previous) => previous.map((item) => (item.job_id === job.job_id ? job : item))),
      );
    }, 3000);
    return () => window.clearInterval(timer);
  }, [project?.project_id, activeJob?.job_id]);

  const stepEditorOpen =
    Boolean(project?.spec_hash) &&
    view.level === "station" &&
    Boolean(currentStation && currentStep) &&
    !stepEditorCollapsed;
  // 左树 / 右侧停靠栏展开或收起，或工站分析/连线切换会改变主舞台画布宽度：立即校正一次视口
  const lastLayoutKey = useRef(`${navOpen}:${dockOpen}:${view.analysisMode || ""}`);
  const [refitSignal, setRefitSignal] = useState(0);
  useEffect(() => {
    const nextKey = `${navOpen}:${dockOpen}:${view.analysisMode || ""}`;
    if (lastLayoutKey.current === nextKey) return;
    lastLayoutKey.current = nextKey;
    if (activeStep === "blueprint") {
      setRefitSignal((n) => n + 1);
    }
  }, [navOpen, dockOpen, view.analysisMode, activeStep]);

  useEffect(() => {
    setStationBranchFilter(null);
  }, [view.station, project?.project_id]);

  useEffect(() => {
    if (!project) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (importModalOpen) return;
      const target = event.target as HTMLElement | null;
      const isEditing =
        target?.tagName === "INPUT" ||
        target?.tagName === "TEXTAREA" ||
        target?.tagName === "SELECT";
      if (
        (event.altKey && event.key === "ArrowLeft") ||
        (!isEditing && event.key === "Escape" && view.level === "station")
      ) {
        event.preventDefault();
        backView();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [project, importModalOpen, view, viewHistory]);

  function enter(station: string) {
    setStepEditorCollapsed(true);
    setViewHistory((previous) => [...previous, view]);
    if (view.level === "project") setSavedProjectView(view);
    setSelectedInterface(null);
    setView({
      ...view,
      level: "station",
      station,
      selected_station: station,
      selected_step: undefined,
      analysisMode: view.analysisMode==="timing"?"timing":"logic",
      stationLogicMode: view.stationLogicMode==="canvas"?"canvas":"sfc",
      viewport: undefined,
    });
  }

  function openStep(station: string, step: number) {
    setStepEditorCollapsed(false);
    if (activeStep !== "runtime") {
      setDockOpen(true);
      setDockTab("editor");
    }
    setViewHistory((previous) => [...previous, view]);
    if (view.level === "project") setSavedProjectView(view);
    setSelectedInterface(null);
    const nextCollapsed = expandCollapsedForStations(
      view.collapsed,
      graphProject.stations,
      new Set([station]),
    );
    setView({
      ...view,
      level: "station",
      station,
      selected_station: station,
      selected_step: step,
      analysisMode: "logic",
      stationLogicMode: "sfc",
      collapsed: nextCollapsed,
      viewport: undefined,
    });
  }

  /** 物理工位没有自己的步序：从总图进到控制它的那一步，并说明为什么落在这一步。 */
  function openControllingStep(station: string, step: number, location?: number) {
    const where =
      location === undefined ? "这个物理工位" : `「${graphProject.locations?.[location] ?? `位置 ${location}`}」`;
    openStep(station, step);
    setNotice(`已定位到${stationText(station)}的第 ${step} 步，可在右侧编辑${where}的控制逻辑。`);
  }

  function backView() {
    const previous = viewHistory[viewHistory.length - 1];
    if (previous) {
      setView(previous);
      setViewHistory((items) => items.slice(0, -1));
      return;
    }
    setView({
      ...(savedProjectView || view),
      level: "project",
      station: undefined,
      selected_step: undefined,
      collapsed: view.collapsed,
      positions: view.positions,
    });
  }

  function returnToProjectOverview() {
    if (view.level === "project") return;
    setViewHistory((previous) => [...previous, view]);
    setView({
      ...view,
      ...(savedProjectView ? { viewport: savedProjectView.viewport } : {}),
      level: "project",
      station: undefined,
      selected_step: undefined,
    });
  }

  function locate(reference: string) {
    if (!project) return;
    if (reference.startsWith("Port.") && currentStation) {
      const target = `${currentStation.station}.${reference.slice(5)}`;
      const link = Object.values(graphProject.links || {}).find((item) => item.target === target);
      if (link) {
        const providerStation = link.source.split(".")[0];
        setOriginView(view);
        enter(providerStation);
        setNotice(`提供者 ${link.source} → ${target}`);
        return;
      }
    }
    if (reference.startsWith("Interface:") || reference.startsWith("Interface.")) {
      const num = reference.slice("Interface:".length);
      const title = graphProject.locations?.[num] || `位置 ${num}`;
      const logic = interfaceLogicSteps(graphProject, Number(num));
      setSelectedInterface(num);
      setNotice(
        logic.length
          ? `「${title}」是物理工位，没有自己的步序：${interfaceLogicSummary(logic)}。双击这个节点，或点下方列出的步骤，即可进入编辑。`
          : `已聚焦物理工位「${title}」：还没有工站的步骤用到它的信号，可在第 ③ 步完成物理 IO 映射。`,
      );
      return;
    }
    if (reference.startsWith("Host:") || reference.startsWith("Host.")) {
      setSelectedInterface("host");
      setNotice("上位机通信接口 (DB_Host)，可在第 ③ 步维护通信字段。");
      return;
    }
    if (reference.startsWith("IO.")) {
      const name = reference.slice(3);
      setNotice(`逻辑信号 ${name}，前往「③ 实体 IO 与通信绑定」即可绑定物理地址。`);
    }
  }

  function locatePortOnOverview(stationId: string, portName: string, linkId?: string) {
    const targetStations = new Set<string>([stationId]);
    if (linkId && graphProject.links?.[linkId]) {
      const link = graphProject.links[linkId];
      targetStations.add(link.source.split(".")[0]);
      targetStations.add(link.target.split(".")[0]);
    }
    const nextCollapsed = expandCollapsedForStations(
      view.collapsed,
      graphProject.stations,
      targetStations,
    );
    setView({
      ...view,
      level: "project",
      station: undefined,
      selected_step: undefined,
      selected_station: stationId,
      selected_port: portName,
      selected_link: linkId,
      collapsed: nextCollapsed,
    });
    setNotice(`已在总图定位端口 ${stationId}.${portName}`);
  }

  async function copyProject() {
    if(!project?.spec_hash)return;
    const next=await blueprintApi<ExtendedBlueprintRecord>(project.project_id,"/copy","POST",{expected_hash:project.spec_hash});
    await list();
    await open(next.project_id,"blueprint");
  }

  async function createBlankProject() {
    const name = newName.trim() || "新建 AF V3.0 工程";
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name,
      source: "blank",
    });
    await list();
    await open(created.project_id, "intake");
    if (firstPrompt.trim()) sessionStorage.setItem(`bp-intake-draft-${created.project_id}`, firstPrompt.trim());
    setIntakePrompt(firstPrompt.trim());
    setFirstPrompt("");
    setNewName("");
  }

  async function importKuka(projectName: string) {
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name: projectName,
      source: "kuka",
    });
    await list();
    await open(created.project_id, "blueprint");
  }

  async function importYaml(projectName: string, files: Record<string, string>) {
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name: projectName,
      source: "yaml",
      files,
    });
    await list();
    await open(created.project_id, "blueprint");
  }

  async function attachExisting(projectId: string) {
    await blueprintApi(projectId, "/attach", "POST", {});
    await list();
    await open(projectId, "blueprint");
  }

  async function importTiaXml(
    projectName: string,
    canvas: CanvasStateData,
    files: TiaImportFile[],
  ) {
    const xmlMap = Object.fromEntries(files.map((item) => [item.name, item.text]));
    const created = await api<ExtendedBlueprintRecord>("/projects/import-tia", {
      name: projectName,
      xml_files: xmlMap,
      canvas,
    });
    await list();
    await open(created.project_id, "blueprint");
  }

  async function renameProject(projectId: string) {
    const trimmed = renamingProjectName.trim();
    if (!trimmed) throw new Error("请输入新的项目名称");
    try {
      await api(`/projects/${projectId}`, { name: trimmed }, "PATCH");
    } catch (caught) {
      if (caught instanceof GatewayError && caught.status === 405) {
        await api(`/projects/${projectId}`, { name: trimmed }, "PUT");
      } else {
        throw caught;
      }
    }
    setRenamingProjectId(null);
    setRenamingProjectName("");
    await list();
  }

  async function deleteProject(projectId: string) {
    await api(`/projects/${projectId}`, {}, "DELETE");
    setDeleteArmedId(null);
    if (localStorage.getItem(LAST_PROJECT) === projectId) {
      localStorage.removeItem(LAST_PROJECT);
    }
    await list();
  }

  // Step 1 Actions
  async function refreshLlmStatus() {
    const fresh = await fetchLlmStatus();
    setLlmStatus(fresh);
    if (fresh.configured) {
      setLlmGuideOpen(false);
      setNotice(`已检测到 LLM：${fresh.model}`);
    } else {
      setLlmGuideOpen(true);
      setError(fresh.reason || "仍未检测到 LLM 配置，请检查环境变量。");
    }
  }

  async function handleIntakeTurn(message: string, selectedOptions?: Record<string, string>) {
    if (!project) return;
    const trimmed = message.trim();
    if (trimmed) {
      sessionStorage.removeItem(`bp-intake-draft-${project.project_id}`);
      setIntakePrompt("");
      setPendingIntakeMessage(trimmed);
    }
    try {
      const res = await postIntakeTurn(project.project_id, message, selectedOptions || {});
      setLlmStatus(res.llm_status);
      setIntakeSession(res.session);
      setIntakeAnalysis(res.preview_analysis ?? null);
      if (res.status === "llm_required") {
        setLlmGuideOpen(true);
        setError(res.message || "请先配置 LLM。");
        if (trimmed) {
          sessionStorage.setItem(`bp-intake-draft-${project.project_id}`, trimmed);
          setIntakePrompt(trimmed);
        }
        return;
      }
      if (res.status === "llm_error") {
        setError(res.message || "LLM 引导调用失败。");
        if (trimmed) {
          sessionStorage.setItem(`bp-intake-draft-${project.project_id}`, trimmed);
          setIntakePrompt(trimmed);
        }
        return;
      }
      setNotice(res.status === "ready" ? "工艺已梳理，请核对设备与动作。" : "");
    } catch (caught) {
      if (trimmed) {
        sessionStorage.setItem(`bp-intake-draft-${project.project_id}`, trimmed);
        setIntakePrompt(trimmed);
      }
      throw caught;
    } finally {
      setPendingIntakeMessage("");
    }
  }

  async function handleResetIntake() {
    if (!project) return;
    const res = await resetIntakeSession(project.project_id);
    setIntakeSession(res.session);
    setLlmStatus(res.llm_status);
    setIntakeAnalysis(null);
    setNotice("已重置工艺引导访谈");
  }

  async function handleAckAssumptions(ids: string[]) {
    if (!project) return;
    const res = await ackAssumptions(project.project_id, ids);
    setProject((prev) => (prev ? { ...prev, assumptions: res.assumptions } : prev));
    setNotice("已确认显式工艺假设");
  }

  async function handleAnalyzeIntake(overrideAnswers?: Record<string, string>) {
    if (!project || !intakePrompt.trim()) return;
    const ans = overrideAnswers ?? intakeAnswers;
    const res = await analyzeBlueprint(project.project_id, intakePrompt.trim(), ans, true, true);
    if (res.status === "llm_required") {
      if (res.llm_status) setLlmStatus(res.llm_status);
      setLlmGuideOpen(true);
      setError(res.message || "请先配置 LLM。");
      return;
    }
    setIntakeAnalysis(res);
    setNotice("工艺分析完成，请核对设备和动作。");
  }

  async function handleGenerateFromIntake() {
    if (!project) return;
    const effectivePrompt = intakePrompt.trim() || intakeSession?.combined_prompt || "";
    if (!effectivePrompt && !intakeAnalysis?.plan) return;
    const res = await generateBlueprint(project.project_id, {
      prompt: effectivePrompt,
      answers: intakeAnswers,
      plan: intakeAnalysis?.plan || null,
      auto_bind_io: true,
      auto_apply_flow_templates: autoApplyFlowTemplates,
      use_llm: true,
      require_llm: true,
      assumptions: intakeSession?.assumptions,
    });
    if (res.analysis && Array.isArray(res.analysis.stations)) setIntakeAnalysis(res.analysis);
    await open(project.project_id, "blueprint");
    // 只报网关真实返回的数字：工站数、违规数、绑定了多少点位
    const parts: string[] = [];
    if (res.compiled_summary) parts.push(`${res.compiled_summary.stations.length} 工站`);
    if (typeof res.compiled_summary?.lint_violations === "number") {
      parts.push(`合规校验 ${res.compiled_summary.lint_violations} 项违规`);
    }
    const binding = generationBindingSummary(res);
    if (binding) parts.push(binding);
    setNotice(`AF V3.0 蓝图生成完成${parts.length ? `（${parts.join("，")}）` : ""}`);
  }

  async function handleUploadDoc(files: File[], docKind: DocKind) {
    if (!project) return;
    const successes: string[] = [];
    const failures: string[] = [];
    let changed = false;
    for (const file of files) {
      setNotice(`正在解析 ${file.name}（${successes.length + failures.length + 1}/${files.length}）`);
      try {
        const res = await uploadDocument(project.project_id, file, docKind);
        const auto = res.auto_binding;
        changed ||= Boolean(auto?.applied?.length);
        setDocuments(previous => [...previous.filter(doc => doc.doc_id !== res.document.doc_id), res.document]);
        setFacts(res.facts);
        const warningCount = res.document.warnings?.length ?? 0;
        const autoText = describeAutoBinding(auto);
        successes.push(
          `「${res.document.filename}」已解析，${documentParseSummary(res.document.stats)}` +
          (autoText ? `。 ${autoText}${pendingBindingText(auto ?? {})}` : "") +
          (warningCount ? `。另有 ${warningCount} 条提醒，见资料列表` : ""),
        );
      } catch (cause) {
        failures.push(`${file.name} · ${parseGatewayDetailSafe(cause)[0]?.message || "解析失败，请检查文件格式"}`);
      }
    }
    setNotice("");
    if (changed) {
      // 自动绑定更新了版本，一批文件只重读一次。
      await open(project.project_id, "intake");
    } else if (successes.length) {
      await refreshDocsAndBindings(project.project_id);
    }
    setNotice(successes.length > 1 ? `已解析 ${successes.length} 份资料，详情见资料列表。` : successes[0] || "");
    if (failures.length) setError(failures.join(" · "));
  }

  async function handleDeleteDoc(docId: string) {
    if (!project) return;
    const res = await deleteDocument(project.project_id, docId);
    setDocuments(res.documents);
    setFacts(res.facts);
    const bind = await getIoBindings(project.project_id, false).catch(() => null);
    setBindingView(bind);
    setNotice("已移除工程资料");
  }

  // Step 2 Proposal & Refinement Actions
  async function makeProposalFor(
    targetProject: ExtendedBlueprintRecord,
    targetChat: ExtendedBlueprintConversation,
    operation: Record<string, unknown>,
  ) {
    const result = await blueprintApi<
      | ExtendedBlueprintProposal
      | (ClarifyPayload & { partial_proposal?: ExtendedBlueprintProposal })
      | ConfirmPlanPayload
      | { kind: "llm_required"; message: string; llm_status?: LlmStatus }
      | { kind: "cancelled"; message: string }
    >(targetProject.project_id, "/proposals", "POST", {
      conversation_id: targetChat.id,
      base_hash: targetProject.spec_hash,
      operation,
    });

    if ("kind" in result && result.kind === "llm_required") {
      if (result.llm_status) setLlmStatus(result.llm_status);
      setLlmGuideOpen(true);
      setError(result.message);
      return false;
    }

    if (operation.kind === "nl" || operation.kind === "create_stations") setPrompt("");
    if ("kind" in result && result.kind === "cancelled") {
      setConfirmPlanByChat((prev) => ({ ...prev, [targetChat.id]: null }));
      setClarifyByChat((prev) => ({ ...prev, [targetChat.id]: null }));
      setNotice(result.message);
      return true;
    }

    if ("kind" in result && result.kind === "confirm_plan") {
      setConfirmPlanByChat((prev) => ({ ...prev, [targetChat.id]: result }));
      setClarifyByChat((prev) => ({ ...prev, [targetChat.id]: null }));
      setCandidatesByChat((prev) => ({ ...prev, [targetChat.id]: [] }));
      setNotice(result.message);
      const refreshed = await blueprintApi<{ conversations: ExtendedBlueprintConversation[] }>(
        targetProject.project_id,
        "/conversations",
      ).then((item) => item.conversations);
      setConversations(refreshed);
      setConversation(refreshed.find((item) => item.id === targetChat.id) || targetChat);
      return true;
    }

    if ("kind" in result && result.kind === "clarify") {
      const validCandidates = (result.candidates || []).filter(
        (c): c is ClarifyCandidate => Boolean(c && typeof c === "object" && typeof c.station === "string" && c.station.trim()),
      );
      setClarifyByChat((prev) => ({ ...prev, [targetChat.id]: { ...result, candidates: validCandidates } }));
      setConfirmPlanByChat((prev) => ({ ...prev, [targetChat.id]: null }));
      setCandidatesByChat((prev) => ({ ...prev, [targetChat.id]: validCandidates }));
      if (result.partial_proposal) {
        setProposal(result.partial_proposal);
        setDockTab("chat");
      }
      if (!result.review) setNotice(result.message);
      const refreshed = await blueprintApi<{ conversations: ExtendedBlueprintConversation[] }>(
        targetProject.project_id,
        "/conversations",
      ).then((item) => item.conversations);
      setConversations(refreshed);
      setConversation(refreshed.find((item) => item.id === targetChat.id) || targetChat);
      return true;
    }

    const draft = result as ExtendedBlueprintProposal;
    setProposal(draft);
    setClarifyByChat((prev) => ({ ...prev, [targetChat.id]: null }));
    setConfirmPlanByChat((prev) => ({ ...prev, [targetChat.id]: null }));
    setCandidatesByChat((prev) => ({ ...prev, [targetChat.id]: [] }));
    setConflict(null);
    setRebasedFrom(null);
    setRebaseReviewed(false);
    setDiagnostics(draft.diagnostics || draft.preview?.diagnostics || []);
    setView((prev) => ({
      ...prev,
      collapsed: expandCollapsedForProposal(
        prev,
        (draft.preview?.project as BlueprintProject) || targetProject.project,
        draft,
        targetProject.files,
      ),
    }));
    const refreshed = await blueprintApi<{ conversations: ExtendedBlueprintConversation[] }>(
      targetProject.project_id,
      "/conversations",
    ).then((item) => item.conversations);
    setConversations(refreshed);
    setConversation(refreshed.find((item) => item.id === targetChat.id) || targetChat);
    if (operation.kind === "create_stations") {
      selectStep("blueprint");
    } else if (dockOpen) {
      setDockTab("chat");
    }
    setNotice(dockOpen ? "已生成草案，请在右侧对话流中核对差异后再应用。" : "已生成草案，可点击上方审查条核对差异。");
  }

  async function makeProposal(operation: Record<string, unknown>) {
    if (!project || !conversation) return true;
    return await makeProposalFor(project, conversation, operation);
  }

  function proposeCoordination(policy:Record<string,unknown>,source:string){
    void run(()=>makeProposal({kind:"coordinate",policy,source,prompt:"核对共享互锁、释放条件与异常复核"}))
  }

  function submitPrompt() {
    if (!project || !prompt.trim()) return;
    if (activeClarify?.review) return;
    const text = prompt.trim();
    const activeChatId = conversation?.id || "";
    setPrompt("");
    if (activeChatId) setPendingUserMessage({ chatId: activeChatId, text });
    void run(async () => {
      try {
        const operation = !project.files["cell.yaml"]
          ? { kind: "create_stations", prompt: text, require_llm: true }
          : {
              kind: "nl",
              prompt: text,
              require_llm: true,
              use_llm: true,
              station: view.level === "station" ? view.station : undefined,
              step: view.level === "station" ? view.selected_step : undefined,
            };
        const ok = await makeProposal(operation);
        if (ok === false) setPrompt(text);
      } catch (caught) {
        setPrompt(text);
        throw caught;
      } finally {
        setPendingUserMessage(null);
      }
    });
  }

  function submitAddDevice() {
    if (!project || !addDevPrompt.trim()) return;
    const { inProcessStation, resolvedTarget, duplicateId, trimmedId } = resolveQuickAddState(
      graphProject.stations,
      view,
      addDevStation,
      addDevId,
      graphProject.device_index,
    );
    if (!resolvedTarget) return;
    if (inProcessStation || graphProject.stations.find((st) => st.station === resolvedTarget)?.role === "process") {
      setError("调度节点不直接挂载物理元件，请切换到对应物理工位后再添加。");
      return;
    }
    if (duplicateId) {
      setError(`设备编号 ${trimmedId} 已存在，请使用全局唯一编号。`);
      return;
    }
    void run(async () => {
      await makeProposal({
        kind: "add_device",
        station: resolvedTarget,
        prompt: addDevPrompt.includes("增加") || addDevPrompt.includes("添加")
          ? addDevPrompt.trim()
          : `给 ${resolvedTarget} 增加${addDevPrompt.trim()}`,
        ...(trimmedId ? { device_id: trimmedId } : {}),
        ...(addDevLocation.trim() ? { location: addDevLocation.trim() } : {}),
      });
      setAddDevPrompt("");
      setAddDevId("");
      setAddDevLocation("");
    });
  }

  // 站内直接编辑：表单的改动先成为草案，审查后才应用
  function submitStepEdit(changes: Record<string, unknown>, prompt: string) {
    if (!currentStation || !currentStep) return;
    void run(() =>
      makeProposal({ kind: "edit_step", station: currentStation.station, step: currentStep.step, changes, prompt }),
    );
  }

  function insertStepAfter(afterStep: number, newStep: number, prompt: string) {
    if (!currentStation) return;
    void run(async () => {
      followUpStep.current = { station: currentStation.station, step: newStep };
      await makeProposal({
        kind: "insert_step",
        station: currentStation.station,
        after_step: afterStep,
        new_step: { step: newStep, name: "新步骤" },
        prompt,
      });
    });
  }

  function deleteStep(stepNo: number, prompt: string) {
    if (!currentStation) return;
    void run(() => makeProposal({ kind: "delete_step", station: currentStation.station, step: stepNo, prompt }));
  }

  function moveStep(edits: ExitEdit[], prompt: string) {
    if (!currentStation) return;
    void run(() => makeProposal({ kind: "set_step_exits", station: currentStation.station, edits, prompt }));
  }

  function connect(connection: Connection) {
    if (!project || !connection.source || !connection.target) return;
    void run(async () => {
      if (view.level === "station") {
        if (connection.sourceHandle !== "next" || connection.targetHandle !== "in") {
          throw new Error("只有步骤的顺序出口可连接到步骤入口");
        }
        const from = Number(connection.source.replace("step:", ""));
        const to = Number(connection.target.replace("step:", ""));
        await makeProposal({
          kind: "edit_step",
          station: view.station,
          step: from,
          changes: { next: to },
          prompt: `将步骤 ${from} 的顺序出口连接到步骤 ${to}`,
        });
      } else {
        const source = connection.source.replace("station:", "");
        const target = connection.target.replace("station:", "");
        const fromPort = graphProject.stations.find((item) => item.station === source)?.ports[
          connection.sourceHandle || ""
        ];
        const toPort = graphProject.stations.find((item) => item.station === target)?.ports[
          connection.targetHandle || ""
        ];
        if (
          !fromPort ||
          !toPort ||
          fromPort.direction !== "out" ||
          toPort.direction !== "in" ||
          fromPort.type !== toPort.type
        ) {
          throw new Error("端口方向或数据类型不兼容，请从输出端连接到同类型输入端");
        }
        await makeProposal({
          kind: "link",
          id: `Link_${Date.now().toString(36)}`,
          source: `${source}.${connection.sourceHandle}`,
          target: `${target}.${connection.targetHandle}`,
          relation: "工站协作",
          role: "data",
        });
      }
    });
  }

  async function applyProposal() {
    if (!project || !conversation || !proposal) return;
    if (rebasedFrom && !rebaseReviewed) {
      setError("请先核对基于新版本重算的前后差异并勾选确认");
      return;
    }
    try {
      await blueprintApi(
        project.project_id,
        `/proposals/${conversation.id}/${proposal.proposal_id}/apply`,
        "POST",
        {},
      );
      await open(project.project_id, activeStep);
      // 刚插入的步骤应用后直接选中，接着就能编辑它
      const follow = followUpStep.current;
      followUpStep.current = null;
      if (follow && proposal.operation?.kind === "insert_step") {
        setView((prev) => ({
          ...prev,
          level: "station",
          station: follow.station,
          selected_station: follow.station,
          selected_step: follow.step,
          viewport: prev.station === follow.station ? prev.viewport : undefined,
        }));
      }
      setVersionDrawerOpen(false);
      setNotice("变更已应用为新版本，AF V3.0 校验通过。");
    } catch (caught) {
      if (caught instanceof GatewayError && caught.status === 409) {
        const detail = (caught.body as { detail?: ConflictState })?.detail;
        if (detail?.state === "conflict") {
          setConflict(detail);
          return;
        }
      }
      throw caught;
    }
  }

  async function rebaseProposal() {
    if (!project || !conversation || !proposal) return;
    const previousSnapshot = {
      proposal_id: proposal.proposal_id,
      base_hash: proposal.base_hash,
      candidate_hash: proposal.candidate_hash,
      diff: proposal.diff,
    };
    const next = await blueprintApi<ExtendedBlueprintProposal>(
      project.project_id,
      `/proposals/${conversation.id}/${proposal.proposal_id}/rebase`,
      "POST",
      {},
    );
    setProposal(next);
    setRebasedFrom(
      next.rebased_from
        ? {
            base_hash: next.rebased_from.base_hash,
            candidate_hash: next.rebased_from.current_hash,
            diff: next.rebased_from.previous_diff,
          }
        : previousSnapshot,
    );
    setRebaseReviewed(false);
    setConflict(null);
    setNotice("已基于当前版本重算，请核对重算前后差异并确认后再应用");
  }

  async function discardProposal() {
    if (!project || !conversation || !proposal) return;
    const discardedId = proposal.proposal_id;
    await blueprintApi(
      project.project_id,
      `/proposals/${conversation.id}/${discardedId}/discard`,
      "POST",
      {},
    );
    setProposal(null);
    setConflict(null);
    setRebasedFrom(null);
    setRebaseReviewed(false);
    setNotice("提案已关闭");
  }

  // Step 3 Binding Actions
  async function handleRefreshBindings(useLlm = false) {
    if (!project) return;
    const bind = await getIoBindings(project.project_id, useLlm);
    setBindingView(bind);
  }

  /** 再跑一轮自动绑定（第 ③ 步按钮）：蓝图改过、新加了信号之后用它补绑。 */
  async function handleAutoBind(useLlm: boolean) {
    if (!project) return;
    const res = await autoBindIo(project.project_id, useLlm);
    if (res.error) throw new Error(res.error);
    const text = describeAutoBinding(res);
    if (res.applied.length) {
      await open(project.project_id, "binding");
    } else {
      setBindingView(res.binding_view ?? (await getIoBindings(project.project_id, false).catch(() => null)));
    }
    const left = res.binding_view?.summary.pending ?? 0;
    setNotice(
      text
        ? `${text}${pendingBindingText(res)}。`
        : left
          ? `没有拿得准的点位可自动绑定，还剩 ${left} 个需要人工确认。`
          : "全部信号都已绑定，不需要再自动绑定。",
    );
  }

  async function handleApplyBindings(
    bindings: { signal: string; address: string; tag_name?: string }[],
    allowManual: boolean,
  ) {
    if (!project) return;
    const res = await applyIoBindings(project.project_id, bindings, allowManual);
    setBindingView(res.binding_view);
    await open(project.project_id, "binding");
    setNotice(
      `已保存实体 IO 绑定（已绑定 ${res.binding_view.summary.bound}/${res.binding_view.summary.total}），IoMapping 与 PLC_IO.xml 已更新。`,
    );
  }

  async function handleApplyHostComm(items: HostCommItem[]) {
    if (!project) return;
    await applyHostComm(project.project_id, items);
    await open(project.project_id, "binding");
    setNotice("已将选中上位机通信字段同步至 DB_Host。");
  }

  // Conversation Helpers
  async function createConversation(title: string, scope: BlueprintConversation["scope"]) {
    if (!project) return;
    const chat = await blueprintApi<ExtendedBlueprintConversation>(
      project.project_id,
      "/conversations",
      "POST",
      { title: title.trim() || `对话 ${conversations.length + 1}`, scope },
    );
    const nextList = [chat, ...conversations];
    setConversations(nextList);
    await switchConversation(chat.id, nextList);
  }

  async function switchConversation(
    id: string,
    overrideList?: ExtendedBlueprintConversation[],
  ) {
    if (!project) return;
    const source = overrideList ?? conversations;
    const selected = source.find((item) => item.id === id);
    if (!selected) return;
    sessionStorage.setItem(`af-blueprint-chat-${project.project_id}`, id);
    setConversation(selected);
    setPrompt("");
    setProposal(null);
    setConflict(null);
    setRebasedFrom(null);
    setRebaseReviewed(false);
    setView((prev) => applyScopeToView(selected.scope, prev));
    const draft = await latestDraft(project.project_id, selected);
    setProposal(draft);
    if (draft && dockOpen) setDockTab("chat");
  }

  async function renameConversation(cid: string, nextTitle: string) {
    if (!project) return;
    const title = nextTitle.trim();
    if (!title) throw new Error("请输入对话名称");
    const updated = await blueprintApi<ExtendedBlueprintConversation>(
      project.project_id,
      `/conversations/${cid}`,
      "PATCH",
      { title },
    ).catch(() => ({ ...conversations.find((c) => c.id === cid)!, title }));
    setConversations((prev) => prev.map((c) => (c.id === cid ? { ...c, title: updated.title } : c)));
    if (conversation?.id === cid) {
      setConversation((prev) => (prev ? { ...prev, title: updated.title } : prev));
    }
  }

  async function toggleArchiveConversation(cid: string, closed: boolean) {
    if (!project) return;
    const updated = await blueprintApi<ExtendedBlueprintConversation>(
      project.project_id,
      `/conversations/${cid}`,
      "PATCH",
      { status: closed ? "closed" : "open" },
    );
    let nextList = conversations.map((c) => (c.id === cid ? { ...c, ...updated } : c));
    if (closed && conversation?.id === cid) {
      const openRemaining = nextList.filter((c) => !c.closed && c.status !== "closed");
      if (openRemaining.length === 0) {
        const fallback = await blueprintApi<ExtendedBlueprintConversation>(
          project.project_id,
          "/conversations",
          "POST",
          { title: "工程对话", scope: "project" },
        );
        nextList = [fallback, ...nextList];
      }
      setConversations(nextList);
      const nextActive = nextList.find((c) => !c.closed && c.status !== "closed") || nextList[0];
      if (nextActive) await switchConversation(nextActive.id, nextList);
      return;
    }
    setConversations(nextList);
    if (conversation?.id === cid) {
      setConversation((prev) => (prev ? { ...prev, ...updated } : prev));
    }
  }

  async function deleteConversation(cid: string) {
    if (!project) return;
    await blueprintApi(project.project_id, `/conversations/${cid}`, "DELETE", {});
    let remaining = conversations.filter((c) => c.id !== cid);
    const openRemaining = remaining.filter((c) => !c.closed && c.status !== "closed");
    if (openRemaining.length === 0) {
      const fallback = await blueprintApi<ExtendedBlueprintConversation>(
        project.project_id,
        "/conversations",
        "POST",
        { title: "工程对话", scope: "project" },
      );
      remaining = [fallback, ...remaining];
    }
    setConversations(remaining);
    if (conversation?.id === cid) {
      const nextActive =
        remaining.find((c) => !c.closed && c.status !== "closed") || remaining[0];
      if (nextActive) {
        await switchConversation(nextActive.id, remaining);
      }
    }
  }

  // Step 4 Delivery Actions
  async function build(targetSpecHash: string, confirmation: string) {
    if (!project || !targetSpecHash) return;
    const job = await blueprintApi<ExtendedNativeJob>(project.project_id, "/native", "POST", {
      expected_hash: targetSpecHash, confirmation,
      expected_source: targetSpecHash === project.spec_hash ? project.source_sha256 : undefined,
      spec_hash: targetSpecHash,
    });
    setJobs((previous) => [job, ...previous]);
    selectStep("delivery");
  }

  async function download(job: ExtendedNativeJob) {
    if (!project) return;
    const url = `${GATEWAY_BASE}${STATION_API}/projects/${project.project_id}/native/${job.job_id}/archive`;
    const response = await fetch(url);
    if (!response.ok) throw new Error("归档下载或校验失败");
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = `AF_${job.job_id.slice(0, 12)}.zap19`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  }

  // -------------------------------------------------------------------------
  // Home Screen (Launchpad)
  // -------------------------------------------------------------------------
  if (!project) {
    const filtered = projects.filter(item => item.name.toLowerCase().includes(projectFilter.trim().toLowerCase()));
    return (
      <div className="bp-root bp-home" data-ui="blueprint-home">
        <header className="bp-home__topbar">
          <div className="bp-home__brand">
            <svg viewBox="0 0 36 36" width="34" height="34" aria-hidden="true">
              <rect width="36" height="36" rx="9" fill="currentColor"/>
              <path d="M8 25 18 7l10 18H17l-3-5h6l-2-4-5 9z" fill="white"/>
            </svg>
            <strong>openControl · 工控蓝图</strong>
          </div>
          <span className="bp-home__target">Siemens TIA V19 · CODESYS V3.5</span>
        </header>

        {error && (
          <div className="bp-error" role="alert">
            {error}
          </div>
        )}

        <div className="bp-home__content">
          <div className="bp-home__hero">
            <div>
              <span className="bp-eyebrow">工程空间　/　新建</span>
              <h1>从工艺描述开始</h1>
              <p>写下设备怎样协作。先核对动作和完成条件，再生成可编辑的蓝图。</p>
            </div>
            <ProjectIllustration />
          </div>
          <div className="bp-card bp-home__create-card">
            <label className="bp-field">
              <span>项目名称</span>
              <input
                value={newName}
                onChange={(event) => setNewName(event.target.value)}
                placeholder="例如：上料装配双站单元"
              />
            </label>

            <label className="bp-field">
              <span>首段工艺描述 · 可选</span>
              <textarea
                rows={3}
                disabled={busy}
                onKeyDown={(e) => {
                  if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    void run(createBlankProject);
                  }
                }}
                value={firstPrompt}
                onChange={(event) => setFirstPrompt(event.target.value)}
                placeholder="例如：上料站发出就绪后，加工站接收任务并回执"
              />
            </label>
            <div className="bp-presets">
              <span className="bp-presets__label">参考工艺</span>
              {CRAFT_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  className="bp-chip-btn"
                  disabled={busy}
                  aria-pressed={firstPrompt === preset.prompt}
                  onClick={() => setFirstPrompt((prev) => appendExample(prev, preset.prompt))}
                >
                  {preset.title}
                </button>
              ))}
            </div>

            <div className="bp-home__actions">
              <button
                type="button"
                className="bp-primary"
                disabled={busy}
                onClick={() => void run(createBlankProject)}
              >
                {busy ? "正在处理…" : "新建项目"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setImportModalOpen(true)}
              >
                导入项目
              </button>
              <span className="bp-home__hint">Ctrl + Enter 新建 · 可稍后绑定 IO</span>
            </div>
          </div>

          <div className="bp-split-line bp-recents">
            <h2>最近项目 <small>{projects.length}</small></h2>
            {projects.length > 0 && <input type="search" aria-label="搜索最近项目" placeholder="搜索项目名称" value={projectFilter} onChange={(e)=>setProjectFilter(e.target.value)} />}
          </div>
          <div className="bp-home__projects">
            {filtered.map((item) => (
              <div key={item.id} className="bp-home__project-card">
                {renamingProjectId === item.id ? (
                  <div className="bp-inline-row">
                    <input
                      aria-label="重命名项目"
                      value={renamingProjectName}
                      onChange={(e) => setRenamingProjectName(e.target.value)}
                    />
                    <button
                      type="button"
                      className="bp-primary"
                      disabled={busy}
                      onClick={() => void run(() => renameProject(item.id))}
                    >
                      保存
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setRenamingProjectId(null);
                        setRenamingProjectName("");
                      }}
                    >
                      取消
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="bp-home__project-open"
                    onClick={() => void run(() => open(item.id))}
                  >
                    <strong>{item.name}</strong>
                    <span>
                      {sourceLabel(item.source)} · {short(item.spec_hash)}
                    </span>
                  </button>
                )}
                <div className="bp-home__project-actions">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      setRenamingProjectId(item.id);
                      setRenamingProjectName(item.name);
                    }}
                  >
                    重命名
                  </button>
                  <button
                    type="button"
                    className={deleteArmedId === item.id ? "bp-danger-armed" : "bp-danger-ghost"}
                    disabled={busy}
                    aria-label={deleteArmedId === item.id ? `确认删除 ${item.name}` : `删除 ${item.name}`}
                    onClick={() => {
                      const click = deleteClick(deleteArmedId, item.id);
                      setDeleteArmedId(click.armed);
                      if (click.remove) void run(() => deleteProject(click.remove));
                    }}
                  >
                    {deleteArmedId === item.id ? "再点一次确认删除" : "删除"}
                  </button>
                </div>
              </div>
            ))}
            {!projects.length ? <p className="bp-muted">新建或导入的工程会保存在这里。</p> :
              !filtered.length &&
              <button type="button" onClick={() => setProjectFilter("")}>没有匹配项目，清除搜索</button>}
          </div>
        </div>

        <BlueprintImportModal
          open={importModalOpen}
          busy={busy}
          importable={importable}
          onClose={() => setImportModalOpen(false)}
          onImportKuka={importKuka}
          onImportYaml={importYaml}
          onAttachExisting={attachExisting}
          onImportTiaXml={importTiaXml}
        />
      </div>
    );
  }

  // -------------------------------------------------------------------------
  // Active 4-Step Workbench
  // -------------------------------------------------------------------------
  const objectStateSummary = deriveObjectStates(project);
  const boundSignals = new Set(bindingView?.rows.filter(row => row.status === "bound").map(row => "IO." + row.signal));
  const allStationIds = graphProject.stations.map((s) => s.station);
  const reviewDiagnostics = [
    ...diagnostics,
    ...(proposal?.diagnostics || []),
    ...(proposal?.preview?.diagnostics || []),
  ];

  // 聚焦的物理工位：它没有自己的步序，列出控制它的步骤，点一下就进到那一步的编辑器
  const focusedInterface =
    selectedInterface && selectedInterface !== "host"
      ? {
          title: graphProject.locations?.[selectedInterface] || `位置 ${selectedInterface}`,
          logic: interfaceLogicSteps(graphProject, Number(selectedInterface)),
        }
      : null;

  const canvasProps = {
    project: graphProject,
    baseProject: proposal ? project.project : undefined,
    view,
    proposal,
    scan: trace || liveScan,
    replayMeta: liveScan && !trace
      ? { live: true, scenarioName: runtime.snapshot?.session?.endpoint || "" }
      : applicableReplay
      ? {
          scenarioName: applicableReplay.scenario_name || "",
          scanIndex,
          firstDiffScan: applicableReplay.first_diff_scan ?? -1,
        }
      : undefined,
    objectStates: [...objectStateSummary.restored, ...objectStateSummary.pending.filter(item =>
      item.kind !== "interface" || !boundSignals.has(item.id))],
    diagnostics: reviewDiagnostics,
    onView: (nextView: BlueprintView) => setView(nextView as ExtendedBlueprintView),
    onEnter: enter,
    onStep: (step: number) => {
      setStepEditorCollapsed(false);
      setDockOpen(true);
      setDockTab("editor");
      setView((previous) => ({ ...previous, selected_step: step }));
    },
    onSelectStation: (stationId: string) => {
      setSelectedInterface(null);
      setView((previous) => ({ ...previous, selected_station: stationId, selected_link: undefined }));
    },
    onSelectLink: (linkId: string) =>
      setView((previous) => ({ ...previous, selected_link: linkId })),
    onConnect: connect,
    onLocate: locate,
    onOpenStep: openControllingStep,
    onTuneFlowNode: (stationId: string, nodeId: string) => {
      setView((previous) => ({ ...previous, level: "station", station: stationId }));
      setTunerNodeId(nodeId);
      setEditorMode("flow");
      setStepEditorCollapsed(false);
      setDockOpen(true);
      setDockTab("editor");
    },
    relayoutSignal,
    fitSignal,
    refitSignal,
    stationIoStats,
    onGoBinding: () => selectStep("binding"),
  };
  const enterStation = enterableStation(view, graphProject);
  const inStation=view.level==="station"&&!!currentStation;
  const showReactFlowCanvas =
    !inStation ||
    (inStation && (activeStep !== "runtime" || !runtimeDebugDrawer));
  const openAnalysis=(sid:string,n:number)=>{
    openStep(sid,n);
    setStepEditorCollapsed(true);
    setDockTab(activeStep === "runtime" ? "runtime" : "chat");
    if (activeStep === "runtime") setRuntimeDebugDrawer(true);
    setView(prev=>({...prev,analysisMode:"logic",stationLogicMode:"sfc"}));
  };
  const handleInsertStationStep = (afterStep: number) => {
    if (!currentStation) return;
    const nextNo = pickNextStepNumber(currentStation, afterStep);
    insertStepAfter(afterStep, nextNo, `在${currentStation.station}第 ${afterStep} 步后插入步 ${nextNo}`);
  };
  const stationBranches = currentStation ? groups(currentStation) : [];
  const deviceView=(monitor:boolean)=>currentStation&&<DeviceAnalysis
    key={project.project_id+analysisHash+(monitor?"monitor":"design")}
    project={graphProject} station={currentStation} view={view} pid={project.project_id}
    candidate={!!proposal} hash={analysisHash} replay={applicableReplay} index={scanIndex}
    liveFrames={liveFrames} live={monitor} onIndex={setScanIndex}
    canvasSlot={
      <BlueprintCanvas
        {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)}
        scan={monitor ? liveScan : trace}
        replayMeta={monitor ? (liveScan ? { live: true } : null) : canvasProps.replayMeta}
      />
    }
    onOpenCellProcess={() => {
      returnToProjectOverview();
    }}
    selectReplay={(value,i)=>{setReplays(value);setScanIndex(i);setStepEditorCollapsed(true)}}
    onView={changes=>{
      if("selected_step" in changes)setStepEditorCollapsed(true);
      if(changes.stationLogicMode === "canvas") setRefitSignal((n) => n + 1);
      setView(v=>({...v,...changes}));
    }}
    onJump={(station,step)=>{openStep(station,step);setStepEditorCollapsed(true);setDockTab(activeStep === "runtime" ? "runtime" : "chat");}}
    onBack={viewHistory.length?backView:undefined}
    onEdit={monitor?undefined:step=>{setView(v=>({...v,selected_step:step}));setEditorMode("raw");setStepEditorCollapsed(false);setDockOpen(true);setDockTab("editor");}}
    onTuneFlowNode={monitor?undefined:nodeId=>{setTunerNodeId(nodeId);setEditorMode("flow");setStepEditorCollapsed(false);setDockOpen(true);setDockTab("editor");}}
    />;

  const llmUnconfigured = Boolean(llmStatus && !llmStatus.configured);
  const canGenerateFromIntake =
    !llmUnconfigured &&
    !intakePrompt.trim() &&
    Boolean(intakeSession?.ready_to_generate) &&
    (intakeSession?.blocking_gaps?.length ?? 0) === 0;
  const currentViewScope: BlueprintConversation["scope"] =
    view.level === "station" && view.station
      ? { level: "station", station: view.station, step: view.selected_step }
      : "project";
  const currentScopeLabel =
    view.level === "station" && view.station
      ? stationText(view.station) + (view.selected_step != null ? ` / 第 ${view.selected_step} 步` : "")
      : "项目总图";
  const attentionCount =
    (proposal ? 1 : 0) +
    (activeConfirmPlan ? 1 : 0) +
    (activeClarify ? 1 : 0) +
    (activeCandidates.length > 0 ? 1 : 0);
  const hasEffectiveBlueprint = Boolean(project.spec_hash || proposal);
  const stationFlowNodes = currentStation?.flow_nodes || [];
  const hasFlowTuner = Boolean(
    hasEffectiveBlueprint && view.level === "station" && currentStation && stationFlowNodes.length > 0,
  );
  const hasStepEditor = Boolean(
    hasEffectiveBlueprint && view.level === "station" && currentStation && (currentStep || hasFlowTuner),
  );
  const dockTabs: DockTabItem[] =
    activeStep === "runtime"
      ? [
          { id: "runtime", label: "实时监控", badge: runtime.connected ? "在线" : undefined },
          { id: "chat", label: "对话", badge: attentionCount || undefined },
        ]
      : [
          {
            id: "chat",
            label: hasEffectiveBlueprint ? "对话" : "工艺访谈",
            badge: attentionCount || undefined,
          },
          ...(hasStepEditor
            ? [
                {
                  id: "editor" as const,
                  label:
                    hasFlowTuner && (!currentStep || editorMode === "flow")
                      ? "流程模板微调"
                      : `步骤编辑 · ${currentStep!.step}`,
                },
              ]
            : []),
        ];
  const effectiveDockTab: DockTabId =
    activeStep === "runtime"
      ? dockTab === "chat"
        ? "chat"
        : "runtime"
      : dockTab === "editor" && hasStepEditor
        ? "editor"
        : "chat";
  const railTitle = hasEffectiveBlueprint
    ? conversation?.title || "工程对话"
    : "工艺访谈";

  const ioSummary = bindingView?.summary;
  const afManifestMeta = (project.af_manifest || {}) as { violations?: unknown[] };
  const afChecked = Array.isArray(afManifestMeta.violations);
  const afViolationsCount = afManifestMeta.violations?.length ?? 0;
  const unconfirmedAssumptionsCount = (project.assumptions || []).filter((a) => !a.confirmed).length;
  const isFullCanvasStage =
    (activeStep === "blueprint" && graphProject.stations.length > 0) ||
    (activeStep === "runtime" && Boolean(project.spec_hash) && graphProject.stations.length > 0);
  const hasCanvasTray =
    selectedInterface === "host" ||
    Boolean(focusedInterface) ||
    showRelations ||
    (showTargetConfig && Boolean(project.spec_hash)) ||
    showSource;

  return (
    <div className="bp-root" data-ui="blueprint-workspace">
      <header className="bp-header">
        <button
          type="button"
          onClick={toggleNavOpen}
          title="展开或收起工程目录 (Ctrl+B)"
          aria-expanded={navOpen}
        >
          {navOpen ? "收起目录" : "目录"}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            setProject(null);
            setReplays(null);
            setProposal(null);
            setView({level:"project"});
            setStepEditorCollapsed(true);
            localStorage.removeItem(LAST_PROJECT);
          }}
        >
          ← 全部项目
        </button>
        <div className="bp-header__title">
          <div className="bp-header__badges">
            <span className="bp-pill bp-pill--accent">AF V3.0</span>
            <small>{sourceLabel(project.source)}</small>
          </div>
          <h1 title={project.name}>{project.name}</h1>
        </div>
        <div className="bp-header__actions">
          {project.spec_hash&&<button type="button" disabled={busy||!!proposal} title="复制当前保存规格与 IO 绑定，原始资料、会话和构建记录保留在原项目" onClick={()=>void run(copyProject)}>创建验证副本</button>}
          {llmStatus && (
            llmStatus.configured ? (
              <span className="bp-pill bp-pill--ok" title={llmStatus.base_url}>
                AI · {llmStatus.model}
              </span>
            ) : (
              <button
                type="button"
                className="bp-pill bp-pill--warn"
                onClick={() => setLlmGuideOpen((prev) => !prev)}
                title={llmStatus.reason}
              >
                连接模型
              </button>
            )
          )}
          <span className="bp-version">
            版本 {short(project.spec_hash)}
            {proposal ? ` → 候选 ${short(proposal.candidate_hash)}` : ""}
          </span>
          <button
            type="button"
            onClick={() => setVersionDrawerOpen((v) => !v)}
          >
            版本历史 ({versions.length})
          </button>
          <button
            type="button"
            className={!dockOpen && attentionCount > 0 ? "bp-primary" : ""}
            onClick={toggleDockOpen}
            title="展开或收起右侧栏 (Ctrl+\)"
          >
            {dockOpen ? "收起对话" : attentionCount > 0 ? `展开对话 (${attentionCount})` : "展开对话"}
          </button>
        </div>
      </header>

      {error && (
        <div className="bp-error" role="alert">
          <div className="bp-error__main">
            <span>{error}</span>
            <button type="button" onClick={() => setError("")}>
              ×
            </button>
          </div>
          {diagnostics.length > 0 && (
            <div className="bp-chip-row">
              {diagnostics.map((diag, index) => (
                <button
                  key={index}
                  type="button"
                  onClick={() => {
                    setView((prev) => focusDiagnosticView(prev, graphProject, diag));
                    selectStep("blueprint");
                  }}
                >
                  定位：{diag.station ? stationText(diag.station) : "总图"}
                  {diag.step !== undefined ? ` / 步骤 ${diag.step}` : ""} — {diag.message}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {llmGuideOpen && (
        <div className="bp-llm-guide" role="region" aria-label="LLM 配置指引">
          <div className="bp-llm-guide__head">
            <strong>连接模型，启用工艺分析和自然语言修改</strong>
            <div className="bp-card__actions">
              <button type="button" className="bp-chip-btn" disabled={busy} onClick={() => void run(refreshLlmStatus)}>
                重新检测
              </button>
              <button type="button" onClick={() => setLlmGuideOpen(false)}>关闭</button>
            </div>
          </div>
          <p className="bp-muted" style={{ margin: 0 }}>
            设置 <code>DEEPSEEK_API_KEY</code>，或同时设置 <code>PLC_LLM_BASE_URL</code>、<code>PLC_LLM_API_KEY</code>、<code>PLC_LLM_MODEL</code> 后点击「重新检测」。离线时仍可编辑步骤和添加元件。
          </p>
        </div>
      )}

      {notice && (
        <div className="bp-notice" role="status">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice("")}>
            ×
          </button>
        </div>
      )}

      <div className="bp-workbench-shell">
      <WorkspaceNavTree
        open={navOpen}
        onToggleOpen={toggleNavOpen}
        onCloseMobile={() => setNavOpen(false)}
        activeStep={activeStep}
        view={view}
        stations={graphProject.stations}
        stationText={stationText}
        hasBlueprint={Boolean(project.spec_hash)}
        documentsCount={documents.length}
        intakePct={intakeSession?.completeness_pct ?? 0}
        ioSummary={ioSummary}
        afChecked={afChecked}
        afViolationsCount={afViolationsCount}
        jobsCount={jobs.length}
        runtimeConnected={runtime.connected}
        bindingSubTab={bindingSubTab}
        deliverySubTab={deliverySubTab}
        onSelectOverview={() => selectStep("overview")}
        onSelectIntake={(focus) => {
          selectStep("intake");
          if (focus === "docs") {
            requestAnimationFrame(() =>
              document.querySelector(".bp-dropzone")?.scrollIntoView({ behavior: "smooth", block: "start" }),
            );
          }
        }}
        onSelectBlueprintOverview={() => {
          selectStep("blueprint");
          returnToProjectOverview();
        }}
        onSelectBlueprintStation={(sid) => {
          selectStep("blueprint");
          if (view.level !== "station" || view.station !== sid) enter(sid);
        }}
        onSelectBinding={(tab) => {
          setBindingSubTab(tab);
          selectStep("binding");
        }}
        onSelectDelivery={(tab) => {
          setDeliverySubTab(tab);
          selectStep("delivery");
        }}
        onSelectRuntimeOverview={() => {
          selectStep("runtime");
          returnToProjectOverview();
        }}
        onSelectRuntimeStation={(sid) => {
          selectStep("runtime");
          if (view.level !== "station" || view.station !== sid) enter(sid);
        }}
      />
      <main className={isFullCanvasStage ? "bp-stage-main is-canvas-stage" : "bp-stage-main"}>
        {!dockOpen && (proposal || activeConfirmPlan || activeClarify || activeCandidates.length > 0) && (
          <div className="bp-draft-banner" role="status" aria-label="待处理工程反馈">
            {proposal ? (
              <>
                <span>
                  有 1 份待审查草案（<code>{short(proposal.base_hash)}</code> →{" "}
                  <code>{short(proposal.candidate_hash)}</code>）
                </span>
                <div className="bp-card__actions">
                  <button
                    type="button"
                    className="bp-primary"
                    onClick={() => {
                      setDockOpen(true);
                      setDockTab("chat");
                    }}
                  >
                    展开审查
                  </button>
                  <button
                    type="button"
                    disabled={busy || Boolean(conflict) || (Boolean(rebasedFrom) && !rebaseReviewed)}
                    onClick={() => void run(applyProposal)}
                  >
                    确认应用
                  </button>
                  <button type="button" disabled={busy} onClick={() => void run(discardProposal)}>
                    丢弃
                  </button>
                </div>
              </>
            ) : activeConfirmPlan ? (
              <>
                <span>有待确认的修改影响计划：{explain(activeConfirmPlan.understood_summary || "")}</span>
                <button
                  type="button"
                  className="bp-primary"
                  onClick={() => {
                    setDockOpen(true);
                    setDockTab("chat");
                  }}
                >
                  展开确认
                </button>
              </>
            ) : (
              <>
                <span>工艺助手需要你补充细节或选择目标步骤</span>
                <button
                  type="button"
                  className="bp-primary"
                  onClick={() => {
                    setDockOpen(true);
                    setDockTab("chat");
                  }}
                >
                  展开查看
                </button>
              </>
            )}
          </div>
        )}

        {activeStep === "overview" && (
          <WorkspaceOverview
            projectName={project.name}
            sourceLabelText={sourceLabel(project.source)}
            specHash={project.spec_hash}
            stations={graphProject.stations}
            stationText={stationText}
            unconfirmedAssumptionsCount={unconfirmedAssumptionsCount}
            documentsCount={documents.length}
            intakePct={intakeSession?.completeness_pct ?? 0}
            ioSummary={ioSummary}
            afChecked={afChecked}
            afViolationsCount={afViolationsCount}
            jobsCount={jobs.length}
            runtimeConnected={runtime.connected}
            dockOpen={dockOpen}
            onSelectStep={(step) => selectStep(step)}
            onSelectStation={(sid) => {
              selectStep("blueprint");
              if (view.level !== "station" || view.station !== sid) enter(sid);
            }}
            onSelectDeliveryTab={(tab) => {
              setDeliverySubTab(tab);
              selectStep("delivery");
            }}
            onOpenChat={() => {
              setDockOpen(true);
              setDockTab("chat");
            }}
          />
        )}

        {activeStep === "intake" && (
          <BlueprintStepIntake
            chatDocked={true}
            coordinationInput={project.spec_hash?<CoordinationIntake key={project.project_id+project.spec_hash} project={project} submit={busy||proposal?undefined:proposeCoordination}/>:undefined}
            prompt={intakePrompt}
            onPromptChange={(value) => {
              sessionStorage.setItem(`bp-intake-draft-${project.project_id}`, value);
              setIntakePrompt(value);
            }}
            answers={intakeAnswers}
            onSelectAnswer={(id, optId) => {
              const next = { ...intakeAnswers, [id]: optId };
              setIntakeAnswers(next);
              void run(() => handleAnalyzeIntake(next));
            }}
            analysis={intakeAnalysis}
            documents={documents}
            facts={facts}
            busy={busy}
            hasBlueprint={Boolean(project.spec_hash)}
            llmStatus={llmStatus}
            intakeSession={intakeSession}
            onIntakeTurn={(msg, opts) => run(() => handleIntakeTurn(msg, opts))}
            onResetIntake={() => run(handleResetIntake)}
            onRefreshLlm={() => run(refreshLlmStatus)}
            onAnalyze={() => run(() => handleAnalyzeIntake())}
            onGenerate={() => run(() => handleGenerateFromIntake())}
            onDraftCommitted={async () => {
              await open(project.project_id, "blueprint");
            }}
            onTransfer={()=>void run(()=>makeProposal({kind:"simple_transfer",prompt:intakePrompt.trim()}))}
            onUploadDocument={(file, kind) => run(() => handleUploadDoc(file, kind))}
            onDeleteDocument={(id) => run(() => handleDeleteDoc(id))}
            onGoStep={(step) => selectStep(step)}
            onSkipToBuilder={() => {
              selectStep("blueprint");
              setFlowModalDefaults(null);
              setFlowModalOpen(true);
            }}
            autoApplyFlowTemplates={autoApplyFlowTemplates}
            onAutoApplyFlowTemplatesChange={setAutoApplyFlowTemplates}
          />
        )}

        {activeStep === "blueprint" && (
          <section className="bp-stage-card" aria-label="步骤 2：逻辑蓝图">
            {(project.assumptions || []).some((a) => !a.confirmed) && (
              <div className="bp-assumptions-bar" role="status">
                <div>
                  <strong>存在 {(project.assumptions || []).filter((a) => !a.confirmed).length} 项待核对工艺假设：</strong>
                  {(project.assumptions || [])
                    .filter((a) => !a.confirmed)
                    .map((a) => a.label)
                    .join("；")}
                </div>
                <button
                  type="button"
                  className="bp-chip-btn"
                  disabled={busy}
                  onClick={() => void run(() => handleAckAssumptions([]))}
                >
                  确认已核对
                </button>
              </div>
            )}
            <div className="bp-card">
              <div className="bp-blueprint-topbar">
                <nav className="bp-breadcrumb" aria-label="画布层级导航">
                  {view.level === "station" && currentStation ? (
                    <>
                      <button type="button" className="bp-chip-btn" onClick={returnToProjectOverview}>
                        ← 返回总图
                      </button>
                      <span className="bp-breadcrumb__sep">/</span>
                      <strong className="bp-breadcrumb__current" title={`工站 ${currentStation.station}`}>
                        {stationText(currentStation.station)}
                      </strong>
                    </>
                  ) : (
                    <strong className="bp-breadcrumb__current">
                      项目总图（{graphProject.stations.length} 站 · 可拖拽节点）
                    </strong>
                  )}
                </nav>

                <div className="bp-card__actions">
                  {view.level === "project" && enterStation && (
                    <button type="button" className="bp-enter-btn" onClick={() => enter(enterStation)}>
                      进入{stationText(enterStation)} →
                    </button>
                  )}
                  <button
                    type="button"
                    className="bp-chip-btn"
                    onClick={() => {
                      setFlowModalDefaults(null);
                      setFlowModalOpen(true);
                    }}
                  >
                    + 新建工位节点
                  </button>
                  {view.level === "station" && currentStation && (
                    <>
                      <button
                        type="button"
                        className="bp-chip-btn"
                        onClick={() => {
                          const anchorStep =
                            view.selected_step ??
                            (stationBranchFilter != null
                              ? stationBranches.find((b) => b.entry === stationBranchFilter)?.steps.at(-1)?.step
                              : currentStation.initial_step) ??
                            currentStation.steps[0]?.step;
                          if (anchorStep != null) handleInsertStationStep(anchorStep);
                        }}
                      >
                        + 添加步骤
                      </button>
                      {currentStation.role !== "process" && (
                        <button
                          type="button"
                          className="bp-chip-btn"
                          onClick={() => {
                            setFlowModalDefaults({
                              mode: "attach_existing",
                              targetStation: currentStation.station,
                              nodeName: currentStation.name,
                            });
                            setFlowModalOpen(true);
                          }}
                        >
                          + 植入取放双流程
                        </button>
                      )}
                    </>
                  )}
                  {showReactFlowCanvas && (
                    <>
                      <button
                        type="button"
                        onClick={() => {
                          setRelayoutSignal((n) => n + 1);
                          setNotice("已重新排布流程图节点");
                        }}
                      >
                        整齐排布
                      </button>
                      <button type="button" onClick={() => setFitSignal((n) => n + 1)}>
                        适配视图
                      </button>
                    </>
                  )}
                  {view.level === "station" && (currentStep || hasFlowTuner) && (
                    <button
                      type="button"
                      className={dockOpen && effectiveDockTab === "editor" ? "" : "bp-primary"}
                      onClick={() => {
                        if (dockOpen && effectiveDockTab === "editor") {
                          setDockTab("chat");
                        } else {
                          if (hasFlowTuner) setEditorMode("flow");
                          setStepEditorCollapsed(false);
                          setDockOpen(true);
                          setDockTab("editor");
                        }
                      }}
                    >
                      {dockOpen && effectiveDockTab === "editor"
                        ? "切回对话"
                        : hasFlowTuner
                          ? "流程微调 / 编辑"
                          : `步骤编辑 · 步 ${currentStep!.step}`}
                    </button>
                  )}
                  <div className="bp-more-menu-wrap" ref={moreMenuRef}>
                    <button
                      type="button"
                      aria-haspopup="menu"
                      aria-expanded={moreMenuOpen}
                      className={
                        moreMenuOpen || showQuickAdd || showRelations || showTargetConfig || showSource
                          ? "bp-chip-btn is-active"
                          : "bp-chip-btn"
                      }
                      onClick={() => setMoreMenuOpen((v) => !v)}
                    >
                      更多 ▾
                    </button>
                    {moreMenuOpen && (
                      <div className="bp-more-menu" role="menu" aria-label="更多工程工具">
                        {graphProject.stations.length > 0 && (
                          <button
                            type="button"
                            role="menuitem"
                            className={showQuickAdd ? "is-active" : undefined}
                            onClick={() => {
                              setShowQuickAdd((v) => !v);
                              setMoreMenuOpen(false);
                            }}
                          >
                            {showQuickAdd ? "✓ 收起添加元件" : "+ 添加元件"}
                          </button>
                        )}
                        <button
                          type="button"
                          role="menuitem"
                          className={showRelations ? "is-active" : undefined}
                          onClick={() => {
                            setShowRelations((v) => !v);
                            setMoreMenuOpen(false);
                          }}
                        >
                          {showRelations ? "✓ 收起关系表" : "关系表"}
                        </button>
                        {project.spec_hash && (
                          <button
                            type="button"
                            role="menuitem"
                            className={showTargetConfig ? "is-active" : undefined}
                            onClick={() => {
                              setShowTargetConfig((v) => !v);
                              setMoreMenuOpen(false);
                            }}
                          >
                            {showTargetConfig ? "✓ 收起目标配置" : "目标配置"}
                          </button>
                        )}
                        <button
                          type="button"
                          role="menuitem"
                          className={showSource ? "is-active" : undefined}
                          onClick={() => {
                            setShowSource((v) => !v);
                            setMoreMenuOpen(false);
                          }}
                        >
                          {showSource ? "✓ 收起源码" : "YAML 规格"}
                        </button>
                      </div>
                    )}
                  </div>
                  <button
                    type="button"
                    className="bp-primary"
                    onClick={() => selectStep("binding")}
                  >
                    下一步：IO 绑定 →
                  </button>
                </div>
              </div>

              {graphProject.coordination && <CoordinationCard policy={graphProject.coordination} state={trace?.coordination}
                frames={applicableReplay?.after.trace} seek={setScanIndex} jump={openAnalysis} />}
              {showQuickAdd && graphProject.stations.length > 0 && (
                <div className="bp-canvas-strip" key={view.station || "overview"}>
                  {(() => {
                  const { physicalStations, inProcessStation, resolvedTarget, duplicateId, trimmedId } = resolveQuickAddState(
                    graphProject.stations,
                    view,
                    addDevStation,
                    addDevId,
                    graphProject.device_index,
                  );
                  return (
                    <div className="bp-quick-add">
                      {view.level !== "station" && physicalStations.length > 0 && (
                        <select
                          aria-label="目标物理工位"
                          value={resolvedTarget}
                          disabled={busy}
                          onChange={(e) => setAddDevStation(e.target.value)}
                        >
                          {physicalStations.map((st) => (
                            <option key={st.station} value={st.station}>
                              {stationText(st.station)}
                            </option>
                          ))}
                        </select>
                      )}
                      <input
                        type="text"
                        value={addDevPrompt}
                        disabled={busy || inProcessStation || !resolvedTarget}
                        placeholder={
                          inProcessStation
                            ? "请进入物理工位添加元件"
                            : `为${stationText(resolvedTarget)}添加元件`
                        }
                        onChange={(e) => setAddDevPrompt(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                            e.preventDefault();
                            submitAddDevice();
                          }
                        }}
                      />
                      {!inProcessStation && resolvedTarget && (
                        <>
                          <input
                            type="text"
                            value={addDevId}
                            disabled={busy}
                            aria-label="设备编号（可选）"
                            placeholder="编号 · ST01-YV02"
                            style={{ maxWidth: 190 }}
                            onChange={(e) => setAddDevId(e.target.value)}
                          />
                          <input
                            type="text"
                            value={addDevLocation}
                            disabled={busy}
                            aria-label="物理位置（可选）"
                            placeholder="安装位置（可选）"
                            style={{ maxWidth: 160 }}
                            onChange={(e) => setAddDevLocation(e.target.value)}
                          />
                        </>
                      )}
                      <button
                        type="button"
                        disabled={busy || inProcessStation || !resolvedTarget || !addDevPrompt.trim() || duplicateId}
                        title={duplicateId ? `设备编号 ${trimmedId} 已存在` : undefined}
                        onClick={submitAddDevice}
                      >
                        + 添加元件
                      </button>
                      {duplicateId && <span className="bp-error-text">编号重复</span>}
                    </div>
                  );
                })()}

                {currentStation && <BlueprintInstanceEditor key={project.project_id+project.spec_hash+currentStation.station+(proposal?.candidate_hash||"")} station={currentStation} busy={busy||!!proposal||!conversation} submit={op=>void run(()=>makeProposal(op))}/>}
                </div>
              )}
              {resourceAnchor&&resourceAnchor.pid===project.project_id&&resourceAnchor.hash===analysisHash&&
                <div className="bp-canvas-strip"><div className="bp-card__actions"><button type="button" onClick={()=>selectStep("delivery")}>← 返回资源分析 · #{resourceAnchor.scan}</button>
                  <span>当前为原始回放。假设条件仅在资源分析页生效。</span>
                  <button type="button" onClick={()=>setResourceAnchor(undefined)}>结束追踪</button>
                </div></div>}
              {inStation && currentStation && stationBranches.length > 1 && (
                <div className="bp-branch-bar" role="group" aria-label="工站分支筛选">
                  <span className="bp-branch-bar__label">流程视图：</span>
                  <button
                    type="button"
                    className={stationBranchFilter === null ? "bp-chip-btn is-active" : "bp-chip-btn"}
                    onClick={() => {
                      setStationBranchFilter(null);
                      setFitSignal((n) => n + 1);
                    }}
                  >
                    全部流程 ({currentStation.steps.length}步)
                  </button>
                  {stationBranches.map((b) => (
                    <button
                      key={b.entry}
                      type="button"
                      className={stationBranchFilter === b.entry ? "bp-chip-btn is-active" : "bp-chip-btn"}
                      onClick={() => {
                        setStationBranchFilter(b.entry);
                        setFitSignal((n) => n + 1);
                      }}
                    >
                      {readable(currentStation, b.title)} ({b.steps.length}步)
                    </button>
                  ))}
                </div>
              )}
              {!inStation&&<WaitingPaths project={graphProject} frame={trace||liveScan} live={!!liveScan&&!trace} onOpen={(sid,no)=>{openAnalysis(sid,no);if(liveScan&&!trace)selectStep("runtime")}}/>}
              {graphProject.stations.length ? (
                <div className="bp-blueprint-body">
                  {inStation ? (
                    <BlueprintCanvas
                      {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)}
                      branchFilter={stationBranchFilter}
                      onInsertStepAfter={handleInsertStationStep}
                    />
                  ) : (
                    <BlueprintCanvas
                      {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)}
                    />
                  )}
                  {!inStation && applicableReplay && (
                    <MiniTimingBar
                      frames={applicableReplay.after.trace}
                      index={scanIndex}
                      onIndex={setScanIndex}
                      onOpenFullTiming={() => selectStep("delivery")}
                    />
                  )}
                </div>
              ) : (
                <div className="bp-empty">
                  当前项目尚未生成可执行工站。可直接从标准工位模板库一键创建（标准取放工位 / 通用作业工位），或前往「① 需求与资料」访谈生成。
                  <div className="bp-card__actions" style={{ marginTop: "12px", justifyContent: "center" }}>
                    <button
                      type="button"
                      className="bp-primary"
                      onClick={() => setFlowModalOpen(true)}
                    >
                      + 新建标准工位节点
                    </button>
                    <button
                      type="button"
                      onClick={() => selectStep("intake")}
                    >
                      前往 ① 需求与资料
                    </button>
                  </div>
                </div>
              )}

              {hasCanvasTray && (
                <div className="bp-canvas-tray">
                  {selectedInterface === "host" && (
                    <div className="bp-sub-notice">
                      当前聚焦上位机通信接口 (DB_Host) — 通信字段请在{" "}
                      <button type="button" onClick={() => selectStep("binding")}>
                        ③ 实体 IO 与通信绑定
                      </button>{" "}
                      中维护。
                    </div>
                  )}
                  {focusedInterface && (
                    <div className="bp-sub-notice bp-interface-focus">
                      <div>
                        <strong>物理工位「{focusedInterface.title}」没有自己的步序</strong>
                        {focusedInterface.logic.length
                          ? " — 它的动作由下面这些步骤控制，点一步即可进入编辑："
                          : " — 还没有工站的步骤用到它的信号。"}
                      </div>
                      {focusedInterface.logic.length > 0 && (
                        <div className="bp-chip-row">
                          {focusedInterface.logic.map((item) => (
                            <button
                              key={`${item.station}:${item.step}`}
                              type="button"
                              className="bp-chip-btn"
                              onClick={() => openControllingStep(item.station, item.step, Number(selectedInterface))}
                            >
                              {stationText(item.station)} · 步骤 {item.step}
                              {item.name ? ` ${item.name}` : ""}
                            </button>
                          ))}
                        </div>
                      )}
                      <div>
                        它的传感器 / 执行元件的物理地址在{" "}
                        <button type="button" onClick={() => selectStep("binding")}>
                          ③ 实体 IO 与通信绑定
                        </button>{" "}
                        里绑定。
                      </div>
                    </div>
                  )}

                  {showRelations && (
                    <section className="bp-relations">
                      <h3>站间通信与协作关系 ({Object.keys(graphProject.links || {}).length})</h3>
                      <div className="bp-table-wrap">
                        <table className="bp-data-table">
                          <thead>
                            <tr>
                              <th>连线 ID</th>
                              <th>关系语义</th>
                              <th>源端口</th>
                              <th>目标端口</th>
                              <th>角色</th>
                              <th>定位</th>
                            </tr>
                          </thead>
                          <tbody>
                            {Object.entries(graphProject.links || {}).map(([lid, lk]) => (
                              <tr key={lid}>
                                <td className="bp-mono">{lid}</td>
                                <td>{lk.relation}</td>
                                <td>{stationText(lk.source.split(".")[0])}<br /><code>{lk.source}</code></td>
                                <td>{stationText(lk.target.split(".")[0])}<br /><code>{lk.target}</code></td>
                                <td>{lk.role}</td>
                                <td>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      locatePortOnOverview(
                                        lk.source.split(".")[0],
                                        lk.source.split(".")[1] || "",
                                        lid,
                                      )
                                    }
                                  >
                                    在总图高亮
                                  </button>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </section>
                  )}

                  {showTargetConfig && project.spec_hash && (
                    <section className="bp-card">
                      <h3>离线构建目标与只读监控</h3>
                      <p className="bp-muted">为新版本生成程序指纹和心跳。填入预期地址不会建立连接。已归档的程序保持原样。</p>
                      <form key={project.spec_hash} onSubmit={e=>{
                        e.preventDefault();
                        const data=new FormData(e.currentTarget);
                        const endpoint=String(data.get("endpoint")).trim();
                        const cpu=String(data.get("cpu")).trim();
                        const delivery_address=String(data.get("delivery_address")).trim();
                        void run(()=>makeProposal({kind:"monitor_endpoint",endpoint,cpu,delivery_address,prompt:"核对离线 CPU、交付地址与监控地址 "+endpoint}));
                      }}>
                        <label>V19 CPU 型号 <input name="cpu" size={38} placeholder="OrderNumber:订货号/V固件版本" defaultValue={project.project.profile?.cpu_type_id||""}/></label>
                        <label>预期 OPC UA 地址（留空关闭标识） <input name="endpoint" placeholder="opc.tcp://主机:端口" defaultValue={project.project.profile?.monitor_endpoint||""}/></label>
                        <label>真机交付地址（留空仅供离线） <input name="delivery_address" placeholder="目标 PLC IPv4 地址" defaultValue={project.project.profile?.delivery_address||""}/></label>
                        <button disabled={busy||!!proposal||!conversation}>预览目标变更</button>
                      </form>
                    </section>
                  )}

                  {showSource && (
                    <section className="bp-source">
                      <h3>工作区 YAML 规格源码</h3>
                      <label className="bp-file-button">
                        载入规格修订，预览差异
                        <input type="file" accept=".json" hidden disabled={busy || !!proposal || !conversation}
                          onChange={(event) => {
                            const file = event.target.files?.[0];
                            event.target.value = "";
                            if (!file) return;
                            void run(async () => {
                              const patch = JSON.parse(await file.text());
                              if (patch.project_id !== project.project_id || patch.base_hash !== project.spec_hash) {
                                throw new Error("修订文件不属于本项目当前版本。");
                              }
                              const files = { ...project.files };
                              if (!patch.files || !Object.keys(patch.files).length) throw new Error("缺少规格修订。");
                              for (const [path, text] of Object.entries(patch.files)) {
                                if (typeof text !== "string" || !(path in files) ||
                                  !/^(cell|stations\/[A-Za-z0-9_]+)\.yaml$/.test(path)) {
                                  throw new Error("仅允许修订当前项目已有的 cell.yaml 和工站 YAML。");
                                }
                                files[path] = text;
                              }
                              await makeProposal({kind:"import_files", files, prompt:"核对已有工站与信号的规格修订"});
                            });
                          }}/>
                      </label>
                      <div className="bp-chip-row" style={{ marginBottom: "8px" }}>
                        {Object.keys(project.files || {}).map((fname) => (
                          <button
                            key={fname}
                            type="button"
                            className={sourceFile === fname ? "bp-chip-btn is-active" : "bp-chip-btn"}
                            onClick={() => setSourceFile(fname)}
                          >
                            {fname}
                          </button>
                        ))}
                      </div>
                      <pre>{project.files[sourceFile || Object.keys(project.files)[0] || ""] || ""}</pre>
                    </section>
                  )}
                </div>
              )}
            </div>
          </section>
        )}

        {activeStep === "binding" && (
          <BlueprintStepBinding
            hasBlueprint={Boolean(project.spec_hash)}
            stationText={stationText}
            bindingView={bindingView}
            busy={busy}
            activeSubTab={bindingSubTab}
            onSubTabChange={setBindingSubTab}
            onRefresh={(useLlm) => run(() => handleRefreshBindings(useLlm))}
            onAutoBind={(useLlm) => run(() => handleAutoBind(useLlm))}
            onApplyBindings={(items, allowManual) =>
              run(() => handleApplyBindings(items, allowManual))
            }
            onApplyHostComm={(items) => run(() => handleApplyHostComm(items))}
            onGoStep={(step) => selectStep(step)}
          />
        )}

        {activeStep === "delivery" && (
          <BlueprintStepDelivery
            project={project}
            proposal={proposal}
            conversation={conversation}
            versions={versions}
            jobs={jobs}
            bindingView={bindingView}
            replays={applicableReplay}
            scanIndex={scanIndex}
            busy={busy}
            activeSubTab={deliverySubTab}
            onSubTabChange={setDeliverySubTab}
            onScanIndexChange={setScanIndex}
            onReplaysChange={(res) => setReplays(res)}
            onDrill={(sid,no)=>{openAnalysis(sid,no);selectStep("blueprint")}}
            anchor={resourceAnchor?.pid===project.project_id&&resourceAnchor.hash===analysisHash?resourceAnchor:undefined}
            onAnchor={(nextAnchor) => {
              setResourceAnchor(nextAnchor);
              if (nextAnchor) setDeliverySubTab("resources");
            }}
            onCoordinate={busy||proposal?undefined:proposeCoordination}
            onUpgrade={()=>void run(()=>makeProposal({kind:"capture_quality",prompt:"分离采集窗口结束与数据有效状态"}))}
            onPin={expected=>void run(()=>makeProposal({kind:"pin_methods",expected,prompt:"核对并锁定现有工程方法版本"}))}
            onBuild={(targetHash,confirmation) => run(() => build(targetHash,confirmation))}
            onDownload={(job) => run(() => download(job))}
            onLocateStep={(sid, step) => {
              setOriginView(view);
              openStep(sid, step);
              selectStep("blueprint");
            }}
            onLocateProvider={(provider: ReplayProviderRef) => {
              setOriginView(view);
              const sid = provider.source.split(".")[0];
              const port = provider.source.split(".")[1] || "";
              if (allStationIds.includes(sid)) {
                locatePortOnOverview(sid, port);
              }
              selectStep("blueprint");
            }}
            onGoStep={(step) => selectStep(step)}
            onError={(msg) => setError(msg)}
          />
        )}

        {activeStep === "runtime" && (
          <section className="bp-stage-card" aria-label="步骤 5：调试运行">
            {!project.spec_hash ? (
              <div className="bp-card">
                <h2>调试前需要一份已保存的蓝图</h2>
                <p>先核对工艺并生成蓝图，再到「验证与生成博途」构建工程。</p>
                <div><button type="button" className="bp-primary" onClick={() => selectStep("intake")}>返回需求与资料</button></div>
              </div>
            ) : (
              <div className="bp-card bp-runtime-canvas-card">
                <div className="bp-blueprint-topbar">
                  <nav className="bp-breadcrumb" aria-label="调试视图导航">
                    {view.level === "station" && currentStation ? (
                      <>
                        <button type="button" className="bp-chip-btn" onClick={returnToProjectOverview}>
                          ← 返回总图
                        </button>
                        <span className="bp-breadcrumb__sep">/</span>
                        <strong className="bp-breadcrumb__current">{stationText(currentStation.station)}</strong>
                      </>
                    ) : (
                      <strong className="bp-breadcrumb__current">
                        实时调试总图（{graphProject.stations.length} 站）
                      </strong>
                    )}
                  </nav>
                  <div className="bp-card__actions">
                    {view.level === "station" && (
                      <button
                        type="button"
                        className={runtimeDebugDrawer ? "bp-chip-btn is-active" : "bp-chip-btn"}
                        onClick={() => setRuntimeDebugDrawer((v) => !v)}
                      >
                        {runtimeDebugDrawer ? "返回流程图" : "波形与等待链排查"}
                      </button>
                    )}
                    <button
                      type="button"
                      className="bp-primary"
                      onClick={() => selectStep("blueprint")}
                    >
                      去蓝图修改逻辑 →
                    </button>
                  </div>
                </div>
                {!inStation&&<WaitingPaths project={graphProject} frame={liveScan} live onOpen={openAnalysis}/>}
                {graphProject.stations.length ? (
                  inStation ? (
                    runtimeDebugDrawer ? (
                      deviceView(true)
                    ) : (
                      <BlueprintCanvas
                        {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)}
                        branchFilter={stationBranchFilter}
                        scan={liveScan}
                        replayMeta={liveScan ? { live: true } : null}
                      />
                    )
                  ) : (
                    <>
                      <BlueprintCanvas {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)} scan={liveScan} replayMeta={liveScan?{live:true}:null} />
                      {liveFrames.length > 0 && (
                        <MiniTimingBar
                          frames={liveFrames}
                          index={liveFrames.length - 1}
                          live
                          onIndex={() => {}}
                          onOpenFullTiming={() => {
                            const firstTarget = view.selected_station || graphProject.stations[0]?.station;
                            if (firstTarget) {
                              enter(firstTarget);
                              setRuntimeDebugDrawer(true);
                              setView((prev) => ({ ...prev, analysisMode: "timing" }));
                            }
                          }}
                        />
                      )}
                    </>
                  )
                ) : (
                  <div className="bp-empty">
                    当前项目尚未生成可执行工站，请先在「① 需求与资料」生成蓝图并在第 ④ 步生成博途工程。
                  </div>
                )}
              </div>
            )}
          </section>
        )}
      </main>

      <WorkspaceRightDock
        open={dockOpen}
        activeTab={effectiveDockTab}
        tabs={dockTabs}
        onTabChange={setDockTab}
        onToggleOpen={toggleDockOpen}
        railTitle={railTitle}
        attentionCount={attentionCount}
      >
        {effectiveDockTab === "runtime" && activeStep === "runtime" ? (
          <BlueprintRuntimePanel
            project={graphProject}
            scl={project.scl}
            jobs={jobs}
            runtime={runtime}
            onLocateStep={(sid, step) => openStep(sid, step)}
            onLocateProvider={(provider: ReplayProviderRef) => {
              const [epSid, epPort] = provider.endpoint.split(".");
              const sid = epSid || provider.source.split(".")[0];
              const port = epPort || provider.source.split(".")[1] || "";
              if (allStationIds.includes(sid) && port) {
                locatePortOnOverview(sid, port);
              } else {
                locate(provider.reference);
              }
            }}
          />
        ) : effectiveDockTab === "editor" && hasStepEditor && currentStation ? (
          <div className="ft-dock-editor">
            {hasFlowTuner && currentStep && (
              <div className="ft-editor-switch" role="tablist" aria-label="编辑视图切换">
                <button
                  type="button"
                  role="tab"
                  aria-selected={editorMode === "flow"}
                  className={editorMode === "flow" ? "bp-chip-btn is-active" : "bp-chip-btn"}
                  onClick={() => setEditorMode("flow")}
                >
                  流程模板微调
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={editorMode === "raw"}
                  className={editorMode === "raw" ? "bp-chip-btn is-active" : "bp-chip-btn"}
                  onClick={() => setEditorMode("raw")}
                >
                  单步详情 · {currentStep.step}
                </button>
              </div>
            )}
            {hasFlowTuner && (!currentStep || editorMode === "flow") ? (
              <FlowNodeTuner
                projectId={project.project_id}
                station={currentStation}
                initialNodeId={tunerNodeId || undefined}
                busy={busy}
                draftPending={Boolean(proposal)}
                onTune={(op) =>
                  void run(async () => {
                    await makeProposal(op);
                    setDockTab("chat");
                  })
                }
                onDetach={(sid, nid) =>
                  void run(async () => {
                    await makeProposal({
                      kind: "detach_flow_node",
                      station: sid,
                      node_id: nid,
                      prompt: `拆解 ${sid} 的标准流程节点模板为普通步骤`,
                    });
                    setDockTab("chat");
                  })
                }
                onSavedTemplate={(tplName) => setNotice(`已将 ${currentStation.station} 保存为自定义模板「${tplName}」`)}
                onSwitchRawEditor={() => setEditorMode("raw")}
              />
            ) : currentStep ? (
              <>
                {stationFlowNodes.some(
                  (fn) => !fn.detached && (fn.locked_steps || []).includes(currentStep.step),
                ) && (
                  <div className="bp-sub-notice" style={{ margin: "10px 12px 0" }}>
                    第 {currentStep.step} 步属于安全骨架步骤，仅可微调超时/稳定延时；如需增删或改写核心动作，请切回「流程模板微调」或先拆解模板。
                  </div>
                )}
                <BlueprintStepEditor
                  key={`${project.project_id}:${currentStation.station}:${currentStep.step}:${proposal?.candidate_hash ?? project.spec_hash}`}
                  project={graphProject}
                  station={currentStation}
                  step={currentStep}
                  busy={busy}
                  draftPending={Boolean(proposal)}
                  onSubmit={submitStepEdit}
                  onInsertAfter={insertStepAfter}
                  onDelete={deleteStep}
                  onMove={moveStep}
                  onClose={() => {
                    setStepEditorCollapsed(true);
                    setDockTab("chat");
                  }}
                />
              </>
            ) : null}
          </div>
        ) : (
          <BlueprintChatDock
            hasBlueprint={hasEffectiveBlueprint}
            activeStep={activeStep}
            busy={busy}
            error={error}
            specHash={project.spec_hash}
            llmStatus={llmStatus}
            onRefreshLlm={() => void run(refreshLlmStatus)}
            intakePrompt={intakePrompt}
            onIntakePromptChange={(value) => {
              sessionStorage.setItem(`bp-intake-draft-${project.project_id}`, value);
              setIntakePrompt(value);
            }}
            intakeSession={intakeSession}
            intakeAnalysis={intakeAnalysis}
            pendingIntakeMessage={pendingIntakeMessage}
            onIntakeTurn={(msg, opts) => void run(() => handleIntakeTurn(msg, opts))}
            onResetIntake={() => void run(handleResetIntake)}
            onGenerateFromIntake={() => void run(handleGenerateFromIntake)}
            canGenerateFromIntake={canGenerateFromIntake}
            conversations={conversations}
            activeConversation={conversation}
            pendingUserMessage={
              pendingUserMessage && conversation && pendingUserMessage.chatId === conversation.id
                ? pendingUserMessage.text
                : ""
            }
            currentScopeLabel={currentScopeLabel}
            currentViewScope={currentViewScope}
            showClosedConversations={showClosedConversations}
            onToggleShowClosed={() => setShowClosedConversations((v) => !v)}
            onCreateConversation={(title, scope) => void run(() => createConversation(title, scope))}
            onSwitchConversation={(id) => void run(() => switchConversation(id))}
            onRenameConversation={(cid, title) => void run(() => renameConversation(cid, title))}
            onToggleArchiveConversation={(cid, closed) =>
              void run(() => toggleArchiveConversation(cid, closed))
            }
            onDeleteConversation={(cid) => void run(() => deleteConversation(cid))}
            prompt={prompt}
            onPromptChange={setPrompt}
            onSubmitPrompt={submitPrompt}
            quickPrompts={quickPrompts}
            proposal={proposal}
            conflict={conflict}
            rebasedFrom={rebasedFrom}
            rebaseReviewed={rebaseReviewed}
            onRebaseReviewedChange={setRebaseReviewed}
            onApplyProposal={() => void run(applyProposal)}
            onRebaseProposal={() => void run(rebaseProposal)}
            onDiscardProposal={() => void run(discardProposal)}
            activeConfirmPlan={activeConfirmPlan}
            onConfirmPlan={(planId) =>
              void run(() => makeProposal({ kind: "confirm_plan", plan_id: planId }))
            }
            onCancelPlan={() => void run(() => makeProposal({ kind: "cancel_plan" }))}
            activeClarify={activeClarify}
            activeCandidates={activeCandidates}
            onSelectCandidate={(station, step) => {
              const latestUserPrompt =
                prompt.trim() ||
                [...(conversation?.messages || [])]
                  .reverse()
                  .find((m) => m.role === "user" && m.text.trim() && m.text.trim() !== "step")
                  ?.text.trim() ||
                "";
              const nextPrompt = latestUserPrompt
                ? `针对 ${station} 步 ${step} 继续处理：${latestUserPrompt}`
                : `调整 ${station} 步 ${step}`;
              const activeChatId = conversation?.id || "";
              if (activeChatId) setPendingUserMessage({ chatId: activeChatId, text: nextPrompt });
              void run(async () => {
                try {
                  await makeProposal({
                    kind: "nl",
                    station,
                    step,
                    prompt: nextPrompt,
                    use_llm: true,
                    require_llm: true,
                  });
                } finally {
                  setPendingUserMessage(null);
                }
              });
            }}
            onLocateStep={(station, step) => openStep(station, step)}
            onScopeReview={(choice) => void run(() => makeProposal({ kind: "review_scope", choice }))}
            onCloseReview={() => void run(() => makeProposal({ kind: "close_review" }))}
            onGoBlueprint={() => selectStep("blueprint")}
            stationText={stationText}
            explain={explain}
          />
        )}
      </WorkspaceRightDock>
      </div>

      <FlowTemplateModal
        open={flowModalOpen}
        busy={busy}
        stations={graphProject.stations}
        initialMode={flowModalDefaults?.mode}
        initialTargetStation={flowModalDefaults?.targetStation}
        initialNodeName={flowModalDefaults?.nodeName}
        onClose={() => setFlowModalOpen(false)}
        onSubmit={(op) =>
          void run(async () => {
            await makeProposal(op);
            setFlowModalOpen(false);
            setDockOpen(true);
            setDockTab("chat");
          })
        }
      />

      {/* Lightweight Version History Drawer */}
      {versionDrawerOpen && (
        <div className="bp-drawer-backdrop" onClick={() => setVersionDrawerOpen(false)}>
          <aside
            className="bp-drawer"
            aria-label="版本历史抽屉"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="bp-drawer__head">
              <strong>版本快照 ({versions.length})</strong>
              <button type="button" onClick={() => setVersionDrawerOpen(false)}>
                × 关闭
              </button>
            </div>

            <div className="bp-drawer__body">
              <div className="bp-drawer__section">
                {versions.length === 0 ? (
                  <p className="bp-muted">暂无已保存的蓝图版本快照。</p>
                ) : (
                  versions.map((ver) => (
                    <button
                      key={ver.spec_hash}
                      type="button"
                      className="bp-mini-card"
                      style={{ width: "100%", textAlign: "left" }}
                      onClick={() =>
                        void run(async () => {
                          await makeProposal({
                            kind: "restore",
                            spec_hash: ver.spec_hash,
                            prompt: `恢复历史版本 ${short(ver.spec_hash)}`,
                          });
                          setVersionDrawerOpen(false);
                        })
                      }
                    >
                      <div className="bp-mono">{short(ver.spec_hash)}</div>
                      <div className="bp-muted">{ver.label}</div>
                    </button>
                  ))
                )}
              </div>
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}
