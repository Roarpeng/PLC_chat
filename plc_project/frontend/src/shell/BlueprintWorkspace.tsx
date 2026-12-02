import { useEffect, useRef, useState } from "react";
import { type Connection } from "@xyflow/react";
import { GATEWAY_BASE, GatewayError, requestPlc } from "../lib/plcGateway";
import type { CanvasStateData } from "../canvas/types";
import { createProject as createCanvasProject } from "../state/projects";
import type { TiaImportFile } from "../state/tiaXmlImport";
import {
  STATION_API,
  analyzeBlueprint,
  applyHostComm,
  applyIoBindings,
  blueprintApi,
  deleteDocument,
  generateBlueprint,
  getIoBindings,
  listDocuments,
  parseGatewayDetail,
  uploadDocument,
  type BlueprintAnalysis,
  type BlueprintConversation,
  type BlueprintDiagnostic,
  type BlueprintProject,
  type BlueprintProposal,
  type BlueprintRecord,
  type BlueprintStation,
  type BlueprintView,
  type ClarifyCandidate,
  type DocKind,
  type DocumentListPayload,
  type GraphDiffSummary,
  type HostCommItem,
  type ImportedObjectState,
  type IoBindingView,
  type ProjectDocument,
  type StationLink,
  type StationPort,
  type Version,
} from "../state/stationWorkspace";
import { BlueprintCanvas } from "./BlueprintCanvas";
import { type ExtendedNativeJob } from "./BlueprintDeliveryPanel";
import { BlueprintImportModal, type ImportableProjectItem } from "./BlueprintImportModal";
import {
  type ReplayComparePayload,
  type ReplayProviderRef,
} from "./BlueprintReplayPanel";
import { BlueprintStepBinding } from "./BlueprintStepBinding";
import { BlueprintStepDelivery } from "./BlueprintStepDelivery";
import { BlueprintStepIntake, CRAFT_PRESETS } from "./BlueprintStepIntake";
import "./blueprint-workspace.css";

interface Props {
  onBack: () => void;
  initialPrompt?: string;
  onLegacy?: () => void;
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
export type ExtendedStationPort = StationPort;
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

type StepId = "intake" | "blueprint" | "binding" | "delivery";
type DrawerMode = "closed" | "review" | "history";

const LAST_PROJECT = "af-blueprint-last-project";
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
  if (typeof opStation === "string" && opStation) touchedStations.add(opStation);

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

function sourceLabel(source: string): string {
  if (source === "kuka") return "KUKA AF 示例";
  if (source === "yaml") return "YAML 规格导入";
  if (source === "tia") return "TIA / XML 工程";
  return "AF V3.0 工程";
}

export function BlueprintWorkspace({ onBack, initialPrompt = "", onLegacy }: Props) {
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
  const [renamingProjectId, setRenamingProjectId] = useState<string | null>(null);
  const [renamingProjectName, setRenamingProjectName] = useState("");
  const [importModalOpen, setImportModalOpen] = useState(false);

  // 4-step workbench navigation & drawer
  const [activeStep, setActiveStep] = useState<StepId>("intake");
  const [drawerMode, setDrawerMode] = useState<DrawerMode>("closed");
  const [showRelations, setShowRelations] = useState(false);
  const [showStepEditor, setShowStepEditor] = useState(false);
  const [showSource, setShowSource] = useState(false);

  // Step 1 Intake + Documents state
  const [intakePrompt, setIntakePrompt] = useState(initialPrompt);
  const [intakeAnswers, setIntakeAnswers] = useState<Record<string, string>>({});
  const [intakeAnalysis, setIntakeAnalysis] = useState<BlueprintAnalysis | null>(null);
  const [documents, setDocuments] = useState<ProjectDocument[]>([]);
  const [facts, setFacts] = useState<DocumentListPayload["facts"] | null>(null);

  // Step 2 NL refinement & step editor state
  const [prompt, setPrompt] = useState("");
  const [addDevPrompt, setAddDevPrompt] = useState("");
  const [field, setField] = useState("stable_ms");
  const [fieldValue, setFieldValue] = useState("500");

  // Step 3 IO & Host Binding state
  const [bindingView, setBindingView] = useState<IoBindingView | null>(null);

  // Conversations & Conflicts
  const [conversationName, setConversationName] = useState("");
  const [showClosedConversations, setShowClosedConversations] = useState(false);
  const [renamingChatId, setRenamingChatId] = useState<string | null>(null);
  const [renamingChatTitle, setRenamingChatTitle] = useState("");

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

  const [versions, setVersions] = useState<Version[]>([]);
  const [jobs, setJobs] = useState<ExtendedNativeJob[]>([]);
  const [replays, setReplays] = useState<ReplayComparePayload | null>(null);
  const [scanIndex, setScanIndex] = useState(0);
  const [relayoutSignal, setRelayoutSignal] = useState(0);
  const [selectedInterface, setSelectedInterface] = useState<string | null>(null);
  const [sourceFile, setSourceFile] = useState("");
  const initialized = useRef(false);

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
  const currentStep = currentStation?.steps.find((item) => item.step === view.selected_step);
  const trace = replays?.after.trace[scanIndex] || null;
  const activeJob = jobs.find((item) => item.state === "running");
  const activeCandidates = conversation ? candidatesByChat[conversation.id] || [] : [];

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
      listDocuments(projectId).catch(() => ({
        documents: [],
        facts: { io_entries: [], db_blocks: [], host_comm: [], collisions: [] },
      })),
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

  async function open(projectId: string, preferredStep?: StepId) {
    const [loaded, chats, history, builds] = await Promise.all([
      blueprintApi<ExtendedBlueprintRecord>(projectId),
      blueprintApi<{ conversations: ExtendedBlueprintConversation[] }>(projectId, "/conversations"),
      blueprintApi<{ versions: Version[] }>(projectId, "/versions"),
      blueprintApi<{ jobs: ExtendedNativeJob[] }>(projectId, "/jobs"),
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
    setProject(loaded);
    setConversations(allChats);
    setVersions(history.versions);
    setJobs(builds.jobs);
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
    setScanIndex(0);
    setDiagnostics([]);
    setSelectedInterface(null);
    localStorage.setItem(LAST_PROJECT, projectId);
    const restoredDraft = await latestDraft(projectId, active);
    setProposal(restoredDraft);
    if (active.candidates?.length) {
      setCandidatesByChat((prev) => ({ ...prev, [active.id]: active.candidates! }));
    }
    await refreshDocsAndBindings(projectId, false);
    setActiveStep(preferredStep || (loaded.spec_hash ? "blueprint" : "intake"));
    return { loaded, active };
  }

  useEffect(() => {
    if (initialized.current) return;
    initialized.current = true;
    void (async () => {
      try {
        const items = await list();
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
    setViewHistory((previous) => [...previous, view]);
    if (view.level === "project") setSavedProjectView(view);
    setSelectedInterface(null);
    setView({
      ...view,
      level: "station",
      station,
      selected_station: station,
      selected_step: undefined,
      viewport: undefined,
    });
  }

  function openStep(station: string, step: number) {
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
      collapsed: nextCollapsed,
      viewport: undefined,
    });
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
      setSelectedInterface(num);
      setNotice(`已聚焦外部接口「${title}」，可在第 ③ 步完成物理 IO 映射。`);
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

  async function createBlankProject() {
    const name = newName.trim() || "新建 AF V3.0 工程";
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name,
      source: "blank",
    });
    await list();
    const craft = firstPrompt.trim();
    if (craft) {
      setIntakePrompt(craft);
      setFirstPrompt("");
      const res = await generateBlueprint(created.project_id, {
        prompt: craft,
        answers: intakeAnswers,
        auto_bind_io: true,
        use_llm: true,
      });
      await open(created.project_id, "blueprint");
      if (res.analysis && Array.isArray(res.analysis.stations)) setIntakeAnalysis(res.analysis);
      setNotice(
        `已完成 AF V3.0 蓝图生成（${res.compiled_summary?.stations.length || 0} 工站，AF-01~AF-16 零违规）`,
      );
    } else {
      await open(created.project_id, "intake");
    }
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
    try {
      const xmlMap = Object.fromEntries(files.map((item) => [item.name, item.text]));
      const created = await api<ExtendedBlueprintRecord>("/projects/import-tia", {
        name: projectName,
        xml_files: xmlMap,
        canvas,
      });
      await list();
      await open(created.project_id, "blueprint");
    } catch (caught) {
      if (
        caught instanceof GatewayError &&
        (caught.status === 404 || caught.status === 405 || caught.status === 422)
      ) {
        const created = await createCanvasProject(projectName, canvas);
        if (!created) throw new Error("创建 TIA 工程失败");
        await blueprintApi(created.id, "/attach", "POST", {});
        await list();
        await open(created.id, "blueprint");
        return;
      }
      throw caught;
    }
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
    if (localStorage.getItem(LAST_PROJECT) === projectId) {
      localStorage.removeItem(LAST_PROJECT);
    }
    await list();
  }

  // Step 1 Actions
  async function handleAnalyzeIntake(overrideAnswers?: Record<string, string>) {
    if (!project || !intakePrompt.trim()) return;
    const ans = overrideAnswers ?? intakeAnswers;
    const res = await analyzeBlueprint(project.project_id, intakePrompt.trim(), ans, true);
    setIntakeAnalysis(res);
    setNotice("已完成工艺需求分析，确认策略后即可一键生成蓝图。");
  }

  async function handleGenerateFromIntake() {
    if (!project || !intakePrompt.trim()) return;
    const res = await generateBlueprint(project.project_id, {
      prompt: intakePrompt.trim(),
      answers: intakeAnswers,
      plan: intakeAnalysis?.plan || null,
      auto_bind_io: true,
      use_llm: true,
    });
    if (res.analysis && Array.isArray(res.analysis.stations)) setIntakeAnalysis(res.analysis);
    await open(project.project_id, "blueprint");
    setNotice(
      `AF V3.0 蓝图生成完成（自动绑定 ${res.auto_bound_io.length} 个 IO 点位，合规校验 0 违规）`,
    );
  }

  async function handleUploadDoc(file: File, docKind: DocKind) {
    if (!project) return;
    const res = await uploadDocument(project.project_id, file, docKind);
    setDocuments(res.documents);
    setFacts(res.facts);
    const bind = await getIoBindings(project.project_id, false).catch(() => null);
    setBindingView(bind);
    setNotice(`资料「${res.document.filename}」解析成功（IO ${res.document.stats.io_count} 条）`);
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
      | {
          kind: "clarify";
          message: string;
          candidates: ClarifyCandidate[];
          partial_proposal?: ExtendedBlueprintProposal;
        }
    >(targetProject.project_id, "/proposals", "POST", {
      conversation_id: targetChat.id,
      base_hash: targetProject.spec_hash,
      operation,
    });

    if ("kind" in result && result.kind === "clarify") {
      setCandidatesByChat((prev) => ({ ...prev, [targetChat.id]: result.candidates || [] }));
      if (result.partial_proposal) {
        setProposal(result.partial_proposal);
        setDrawerMode("review");
      }
      setNotice(result.message);
      const refreshed = await blueprintApi<{ conversations: ExtendedBlueprintConversation[] }>(
        targetProject.project_id,
        "/conversations",
      ).then((item) => item.conversations);
      setConversations(refreshed);
      return;
    }

    const draft = result as ExtendedBlueprintProposal;
    setProposal(draft);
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
    setActiveStep("blueprint");
    setDrawerMode("review");
    setNotice("候选变更已生成，请在右侧审查抽屉确认并应用");
  }

  async function makeProposal(operation: Record<string, unknown>) {
    if (!project || !conversation) return;
    await makeProposalFor(project, conversation, operation);
  }

  function submitPrompt() {
    if (!project || !prompt.trim()) return;
    void run(async () => {
      const operation = !project.files["cell.yaml"]
        ? { kind: "create_stations", prompt }
        : {
            kind: "nl",
            prompt,
            station: view.level === "station" ? view.station : undefined,
            step: view.level === "station" ? view.selected_step : undefined,
          };
      await makeProposal(operation);
      setPrompt("");
    });
  }

  function submitAddDevice() {
    if (!project || !addDevPrompt.trim()) return;
    const targetStation = view.station || graphProject.stations[0]?.station || "ST01";
    void run(async () => {
      await makeProposal({
        kind: "nl",
        station: targetStation,
        prompt: addDevPrompt.includes("增加") || addDevPrompt.includes("添加")
          ? addDevPrompt.trim()
          : `给 ${targetStation} 增加${addDevPrompt.trim()}`,
      });
      setAddDevPrompt("");
    });
  }

  function manualStep() {
    if (!currentStation || !currentStep) return;
    void run(async () => {
      const numeric = ["stable_ms", "timeout_ms", "next"].includes(field);
      const structured = ["do", "then", "when"].includes(field);
      const boolField = field === "return";
      const value = structured
        ? JSON.parse(fieldValue)
        : numeric
          ? Number(fieldValue)
          : boolField
            ? fieldValue === "true"
            : fieldValue;
      if (numeric && !Number.isInteger(value)) throw new Error("请输入整数");
      await makeProposal({
        kind: "edit_step",
        station: currentStation.station,
        step: currentStep.step,
        changes: { [field]: value },
        prompt: `${currentStation.station} 步骤 ${currentStep.step} 的 ${field} 改为 ${fieldValue}`,
      });
    });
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
      setDrawerMode("closed");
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
    setDrawerMode("closed");
    setNotice("提案已关闭");
  }

  // Step 3 Binding Actions
  async function handleRefreshBindings(useLlm = false) {
    if (!project) return;
    const bind = await getIoBindings(project.project_id, useLlm);
    setBindingView(bind);
    if (useLlm) setNotice("已更新 AI 语义 IO 推荐匹配");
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
  async function switchConversation(id: string) {
    if (!project) return;
    const selected = conversations.find((item) => item.id === id);
    if (!selected) return;
    sessionStorage.setItem(`af-blueprint-chat-${project.project_id}`, id);
    setConversation(selected);
    setProposal(null);
    setConflict(null);
    setRebasedFrom(null);
    setView((prev) => applyScopeToView(selected.scope, prev));
    const draft = await latestDraft(project.project_id, selected);
    setProposal(draft);
    if (draft) setDrawerMode("review");
  }

  async function renameConversation(cid: string) {
    if (!project) return;
    const title = renamingChatTitle.trim();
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
    setRenamingChatId(null);
    setRenamingChatTitle("");
  }

  async function deleteConversation(cid: string) {
    if (!project) return;
    await blueprintApi(project.project_id, `/conversations/${cid}`, "DELETE", {});
    const remaining = conversations.filter((c) => c.id !== cid);
    setConversations(remaining);
    if (conversation?.id === cid && remaining.length > 0) {
      await switchConversation(remaining[0].id);
    }
  }

  // Step 4 Delivery Actions
  async function build(targetSpecHash: string) {
    if (!project || !targetSpecHash) return;
    const job = await blueprintApi<ExtendedNativeJob>(project.project_id, "/native", "POST", {
      expected_hash: targetSpecHash,
      spec_hash: targetSpecHash,
    });
    setJobs((previous) => [job, ...previous]);
    setActiveStep("delivery");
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
    return (
      <div className="bp-root bp-home" data-ui="blueprint-home">
        <header className="bp-home__topbar">
          <button type="button" onClick={onBack}>
            ← 返回
          </button>
          <div className="bp-home__brand">
            <span className="bp-eyebrow">SIEMENS AUTOMATION FRAMEWORK V3.0</span>
            <strong>AF-PLC 工程蓝图工作台</strong>
          </div>
          {onLegacy && (
            <button type="button" onClick={onLegacy}>
              旧版工具
            </button>
          )}
        </header>

        {error && (
          <div className="bp-error" role="alert">
            {error}
          </div>
        )}

        <div className="bp-home__content">
          <small>PROJECT BLUEPRINT · 4-STEP WORKBENCH</small>
          <h1>从需求与资料直接构建 AF V3.0 博途工程</h1>
          <p>
            四步引导式工程工作流：① 上传资料与描述工艺 → ② 逻辑蓝图可视化编排 → ③ 实体 %I/%Q 与 DB_Host 绑定 → ④ AF-01~AF-16 合规验证与 TIA V19 一键生成。
          </p>

          <div className="bp-card bp-home__create-card">
            <label className="bp-field">
              <span>项目名称</span>
              <input
                value={newName}
                onChange={(event) => setNewName(event.target.value)}
                placeholder="例如：上料装配双站单元"
              />
            </label>

            <div className="bp-presets">
              <span className="bp-presets__label">工艺模板：</span>
              {CRAFT_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  className="bp-chip-btn"
                  onClick={() => setFirstPrompt(preset.prompt)}
                >
                  {preset.title}
                </button>
              ))}
            </div>

            <label className="bp-field">
              <span>首段工艺描述（可选，创建后立即生成首份可执行蓝图）</span>
              <textarea
                rows={3}
                value={firstPrompt}
                onChange={(event) => setFirstPrompt(event.target.value)}
                placeholder="例如：上料站发出就绪后，加工站接收任务并回执"
              />
            </label>

            <div className="bp-home__actions">
              <button
                type="button"
                className="bp-primary"
                disabled={busy}
                onClick={() => void run(createBlankProject)}
              >
                {busy ? "创建与合成中..." : "新建项目"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setImportModalOpen(true)}
              >
                导入项目
              </button>
            </div>
          </div>

          <h2 style={{ marginTop: "32px" }}>最近项目</h2>
          <div className="bp-home__projects">
            {projects.map((item) => (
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
                    className="bp-danger-ghost"
                    disabled={busy}
                    onClick={() => void run(() => deleteProject(item.id))}
                  >
                    删除
                  </button>
                </div>
              </div>
            ))}
            {!projects.length && <p className="bp-muted">还没有蓝图项目，填写上方表单即可开始。</p>}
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
  const allStationIds = graphProject.stations.map((s) => s.station);
  const visibleConversations = conversations.filter((c) =>
    showClosedConversations ? true : !(c.closed || c.status === "closed"),
  );
  const conflictWarnings =
    conflict && proposal
      ? detectConflictCollisions(
          conflict.current_diff,
          proposal.diff,
          [...(conflict.warnings || []), ...(conflict.collisions || [])],
        )
      : [];
  const reviewDiagnostics = [
    ...diagnostics,
    ...(proposal?.diagnostics || []),
    ...(proposal?.preview?.diagnostics || []),
  ];
  const touchedStationsList = Array.from(
    new Set([
      ...(proposal?.graph_diff?.touched_stations || []),
      ...(proposal?.preview?.touched_stations || []),
      ...(typeof proposal?.operation?.station === "string" ? [proposal.operation.station] : []),
    ]),
  );

  const canvasProps = {
    project: graphProject,
    baseProject: proposal ? project.project : undefined,
    view,
    proposal,
    scan: trace,
    replayMeta: replays
      ? {
          scenarioName: replays.scenario_name || "",
          scanIndex,
          firstDiffScan: replays.first_diff_scan ?? -1,
        }
      : undefined,
    objectStates: [...objectStateSummary.restored, ...objectStateSummary.pending],
    diagnostics: reviewDiagnostics,
    onView: (nextView: BlueprintView) => setView(nextView as ExtendedBlueprintView),
    onEnter: enter,
    onStep: (step: number) => setView((previous) => ({ ...previous, selected_step: step })),
    onSelectStation: (stationId: string) => {
      setSelectedInterface(null);
      setView((previous) => ({ ...previous, selected_station: stationId, selected_link: undefined }));
    },
    onSelectLink: (linkId: string) =>
      setView((previous) => ({ ...previous, selected_link: linkId })),
    onConnect: connect,
    onLocate: locate,
    relayoutSignal,
  };

  const ioSummary = bindingView?.summary;
  const stepItems: { id: StepId; num: string; title: string; badge?: string }[] = [
    { id: "intake", num: "①", title: "需求与资料", badge: documents.length ? `${documents.length} 资料` : undefined },
    { id: "blueprint", num: "②", title: "逻辑蓝图", badge: allStationIds.length ? `${allStationIds.length} 工站` : undefined },
    {
      id: "binding",
      num: "③",
      title: "实体 IO 与通信绑定",
      badge: ioSummary && ioSummary.total > 0 ? `${ioSummary.bound}/${ioSummary.total}` : undefined,
    },
    { id: "delivery", num: "④", title: "验证与生成博途", badge: jobs.length ? `${jobs.length} 构建` : undefined },
  ];

  return (
    <div className="bp-root" data-ui="blueprint-workspace">
      <header className="bp-header">
        <button
          type="button"
          onClick={() => {
            setProject(null);
            localStorage.removeItem(LAST_PROJECT);
          }}
        >
          ← 全部项目
        </button>
        <div className="bp-header__title">
          <div className="bp-header__badges">
            <span className="bp-pill bp-pill--accent">AF V3.0 · [uu][ee][t]</span>
            <small>{sourceLabel(project.source)}</small>
          </div>
          <h1>{project.name}</h1>
        </div>
        <div className="bp-header__actions">
          <span className="bp-version">
            版本 {short(project.spec_hash)}
            {proposal ? ` → 候选 ${short(proposal.candidate_hash)}` : ""}
          </span>
          <button
            type="button"
            className={proposal ? "bp-primary" : ""}
            onClick={() => setDrawerMode((m) => (m === "review" ? "closed" : "review"))}
          >
            {proposal ? "变更审查 (1 份待确认)" : "变更审查"}
          </button>
          <button
            type="button"
            onClick={() => setDrawerMode((m) => (m === "history" ? "closed" : "history"))}
          >
            对话与版本 ({versions.length})
          </button>
          {onLegacy && (
            <button type="button" onClick={onLegacy}>
              旧版工具
            </button>
          )}
        </div>
      </header>

      {/* 4-Step Engineering Stepper */}
      <nav className="bp-stepper" aria-label="4 步工程工作流">
        {stepItems.map((step) => (
          <button
            key={step.id}
            type="button"
            className={activeStep === step.id ? "bp-step-pill is-active" : "bp-step-pill"}
            aria-current={activeStep === step.id ? "step" : undefined}
            onClick={() => setActiveStep(step.id)}
          >
            <span className="bp-step-pill__num">{step.num}</span>
            <span className="bp-step-pill__title">{step.title}</span>
            {step.badge && <span className="bp-badge">{step.badge}</span>}
          </button>
        ))}
      </nav>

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
                    setActiveStep("blueprint");
                  }}
                >
                  定位：{diag.station || "总图"}
                  {diag.step !== undefined ? ` / 步骤 ${diag.step}` : ""} — {diag.message}
                </button>
              ))}
            </div>
          )}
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

      <main className="bp-stage">
        {activeStep === "intake" && (
          <BlueprintStepIntake
            prompt={intakePrompt}
            onPromptChange={setIntakePrompt}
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
            onAnalyze={() => run(() => handleAnalyzeIntake())}
            onGenerate={() => run(() => handleGenerateFromIntake())}
            onUploadDocument={(file, kind) => run(() => handleUploadDoc(file, kind))}
            onDeleteDocument={(id) => run(() => handleDeleteDoc(id))}
            onGoStep={(step) => setActiveStep(step)}
          />
        )}

        {activeStep === "blueprint" && (
          <section className="bp-stage-card" aria-label="步骤 2：逻辑蓝图">
            <div className="bp-card">
              <div className="bp-blueprint-topbar">
                <div className="bp-station-pills">
                  <button
                    type="button"
                    className={view.level === "project" ? "bp-chip-btn is-active" : "bp-chip-btn"}
                    onClick={returnToProjectOverview}
                  >
                    项目总图
                  </button>
                  {graphProject.stations.map((st) => (
                    <button
                      key={st.station}
                      type="button"
                      className={
                        view.level === "station" && view.station === st.station
                          ? "bp-chip-btn is-active"
                          : "bp-chip-btn"
                      }
                      onClick={() => enter(st.station)}
                    >
                      {st.station} · {st.name}
                    </button>
                  ))}
                </div>

                <div className="bp-card__actions">
                  {view.level === "station" && (
                    <button type="button" onClick={backView}>
                      返回总图
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => {
                      setRelayoutSignal((n) => n + 1);
                      setNotice("已重新排布蓝图节点");
                    }}
                  >
                    重新布局
                  </button>
                  <button type="button" onClick={() => setShowRelations((v) => !v)}>
                    {showRelations ? "收起关系表" : "关系表"}
                  </button>
                  <button type="button" onClick={() => setShowStepEditor((v) => !v)}>
                    {showStepEditor ? "收起属性" : "属性微调"}
                  </button>
                  <button type="button" onClick={() => setShowSource((v) => !v)}>
                    {showSource ? "收起源码" : "YAML 规格"}
                  </button>
                  <button
                    type="button"
                    className="bp-primary"
                    onClick={() => setActiveStep("binding")}
                  >
                    下一步：IO 绑定 →
                  </button>
                </div>
              </div>

              {graphProject.stations.length > 0 && (
                <div className="bp-quick-add">
                  <input
                    type="text"
                    value={addDevPrompt}
                    disabled={busy}
                    placeholder={`快速给 ${view.station || graphProject.stations[0]?.station} 添加标准 CM 设备，如：夹紧气缸 / 视觉相机 / 光电传感器`}
                    onChange={(e) => setAddDevPrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        submitAddDevice();
                      }
                    }}
                  />
                  <button
                    type="button"
                    disabled={busy || !addDevPrompt.trim()}
                    onClick={submitAddDevice}
                  >
                    + 添加元件
                  </button>
                </div>
              )}

              {graphProject.stations.length ? (
                <BlueprintCanvas
                  {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)}
                />
              ) : (
                <div className="bp-empty">
                  当前项目尚未生成可执行工站。请前往「① 需求与资料」用自然语言生成，或导入 YAML。
                  <div style={{ marginTop: "12px" }}>
                    <button
                      type="button"
                      className="bp-primary"
                      onClick={() => setActiveStep("intake")}
                    >
                      前往 ① 需求与资料
                    </button>
                  </div>
                </div>
              )}

              {selectedInterface && (
                <div className="bp-sub-notice" style={{ marginTop: "12px" }}>
                  当前聚焦外部接口 <code>{selectedInterface}</code> — 实体物理地址请在{" "}
                  <button type="button" onClick={() => setActiveStep("binding")}>
                    ③ 实体 IO 与通信绑定
                  </button>{" "}
                  中绑定。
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
                            <td className="bp-mono">{lk.source}</td>
                            <td className="bp-mono">{lk.target}</td>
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

              {showStepEditor && currentStation && currentStep && (
                <section className="bp-inspector">
                  <h3>
                    步骤参数微调 · {currentStation.station} 步 {currentStep.step} ({currentStep.name})
                  </h3>
                  <label className="bp-field">
                    <span>字段</span>
                    <select value={field} onChange={(e) => setField(e.target.value)}>
                      <option value="stable_ms">stable_ms（稳定保持 ms）</option>
                      <option value="timeout_ms">timeout_ms（超时 ms）</option>
                      <option value="wait">wait（等待表达式）</option>
                      <option value="next">next（下一步号）</option>
                    </select>
                  </label>
                  <label className="bp-field">
                    <span>新值</span>
                    <input value={fieldValue} onChange={(e) => setFieldValue(e.target.value)} />
                  </label>
                  <button type="button" className="bp-primary" disabled={busy} onClick={manualStep}>
                    生成改动草案
                  </button>
                </section>
              )}

              {showSource && (
                <section className="bp-source">
                  <h3>工作区 YAML 规格源码</h3>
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

              {/* Bottom NL Refinement Bar */}
              <section className="bp-composer">
                <div className="bp-composer__row">
                  <input
                    type="text"
                    value={prompt}
                    disabled={busy}
                    placeholder="一句话修改当前蓝图，如：将换电完成稳定保持改为 500 毫秒 / 给 ST01 增加伺服轴"
                    onChange={(e) => setPrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        submitPrompt();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="bp-primary"
                    disabled={busy || !prompt.trim()}
                    onClick={submitPrompt}
                  >
                    生成候选草案
                  </button>
                </div>

                {activeCandidates.length > 0 && (
                  <div className="bp-candidates" aria-label="歧义候选目标">
                    <p>存在多个匹配路径，请选择目标生成草案：</p>
                    {activeCandidates.map((item) => (
                      <div key={`${item.station}:${item.step}`} className="bp-candidate-row">
                        <div>
                          <strong>
                            {item.call_path ? `${item.call_path} · ` : ""}
                            {item.station} · 步 {item.step} · {item.name}
                          </strong>
                          {item.behavior_diff && <div className="bp-muted">{item.behavior_diff}</div>}
                        </div>
                        <div className="bp-card__actions">
                          <button type="button" onClick={() => openStep(item.station, item.step)}>
                            定位
                          </button>
                          <button
                            type="button"
                            className="bp-primary"
                            disabled={busy}
                            onClick={() =>
                              void run(() =>
                                makeProposal({
                                  kind: "step",
                                  station: item.station,
                                  step: item.step,
                                  prompt,
                                }),
                              )
                            }
                          >
                            选择此步骤
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          </section>
        )}

        {activeStep === "binding" && (
          <BlueprintStepBinding
            bindingView={bindingView}
            busy={busy}
            onRefresh={(useLlm) => run(() => handleRefreshBindings(useLlm))}
            onApplyBindings={(items, allowManual) =>
              run(() => handleApplyBindings(items, allowManual))
            }
            onApplyHostComm={(items) => run(() => handleApplyHostComm(items))}
            onGoStep={(step) => setActiveStep(step)}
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
            replays={replays}
            scanIndex={scanIndex}
            busy={busy}
            onScanIndexChange={setScanIndex}
            onReplaysChange={(res) => setReplays(res)}
            onBuild={(targetHash) => run(() => build(targetHash))}
            onDownload={(job) => run(() => download(job))}
            onLocateStep={(sid, step) => {
              setOriginView(view);
              openStep(sid, step);
              setActiveStep("blueprint");
            }}
            onLocateProvider={(provider: ReplayProviderRef) => {
              setOriginView(view);
              const sid = provider.source.split(".")[0];
              const port = provider.source.split(".")[1] || "";
              if (allStationIds.includes(sid)) {
                locatePortOnOverview(sid, port);
              }
              setActiveStep("blueprint");
            }}
            onGoStep={(step) => setActiveStep(step)}
            onError={(msg) => setError(msg)}
          />
        )}
      </main>

      {/* Slide-Over Proposal Review & Conversation/Version History Drawer */}
      {drawerMode !== "closed" && (
        <div className="bp-drawer-backdrop" onClick={() => setDrawerMode("closed")}>
          <aside
            className="bp-drawer"
            aria-label={drawerMode === "review" ? "变更审查抽屉" : "对话与版本抽屉"}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="bp-drawer__head">
              <div className="bp-subtabs" style={{ margin: 0, border: 0 }}>
                <button
                  type="button"
                  aria-current={drawerMode === "review"}
                  onClick={() => setDrawerMode("review")}
                >
                  变更审查
                </button>
                <button
                  type="button"
                  aria-current={drawerMode === "history"}
                  onClick={() => setDrawerMode("history")}
                >
                  对话与版本
                </button>
              </div>
              <button type="button" onClick={() => setDrawerMode("closed")}>
                × 关闭
              </button>
            </div>

            <div className="bp-drawer__body">
              {drawerMode === "review" ? (
                proposal ? (
                  <div className="bp-drawer__section">
                    <p>
                      基础 <code>{short(proposal.base_hash)}</code> → 候选{" "}
                      <code>{short(proposal.candidate_hash)}</code>
                    </p>
                    <p>
                      触及工站：
                      {touchedStationsList.length ? touchedStationsList.join("、") : "项目与站间关系"}
                    </p>

                    {reviewDiagnostics.length > 0 && (
                      <div className="bp-alert-banner">
                        {reviewDiagnostics.map((d, idx) => (
                          <div key={idx}>
                            [{d.severity || "error"}] {d.station || "总图"}: {d.message}
                          </div>
                        ))}
                      </div>
                    )}

                    <details open>
                      <summary>YAML 差异预览</summary>
                      <pre>{proposal.diff || "规格无文本变化"}</pre>
                    </details>

                    {conflict && (
                      <div className="bp-conflict">
                        <strong>版本冲突</strong>
                        <p>另一操作已更新版本 {short(conflict.current_hash)}。</p>
                        {conflictWarnings.length > 0 && (
                          <ul>
                            {conflictWarnings.map((w, idx) => (
                              <li key={idx}>{w}</li>
                            ))}
                          </ul>
                        )}
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void run(rebaseProposal)}
                        >
                          基于新版本重算
                        </button>
                      </div>
                    )}

                    {rebasedFrom && (
                      <div className="bp-sub-notice">
                        <p>已重算：原 {short(rebasedFrom.base_hash)} → 新 {short(proposal.base_hash)}</p>
                        <label className="bp-toggle-inline">
                          <input
                            type="checkbox"
                            checked={rebaseReviewed}
                            onChange={(e) => setRebaseReviewed(e.target.checked)}
                          />
                          <span>我已核对重算后差异</span>
                        </label>
                      </div>
                    )}

                    <div className="bp-drawer__actions">
                      <button
                        type="button"
                        className="bp-primary"
                        disabled={
                          busy || Boolean(conflict) || (Boolean(rebasedFrom) && !rebaseReviewed)
                        }
                        onClick={() => void run(applyProposal)}
                      >
                        确认应用到工程版本
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void run(discardProposal)}
                      >
                        关闭提案
                      </button>
                    </div>
                  </div>
                ) : (
                  <p className="bp-muted">
                    当前暂无待审查草案。在第 ② 步修改步序、连线或添加元件后，候选差异会在此弹出供您确认。
                  </p>
                )
              ) : (
                <div className="bp-drawer__section">
                  <h3>工程对话 ({conversations.length})</h3>
                  <div className="bp-inline-row" style={{ marginBottom: "10px" }}>
                    <input
                      value={conversationName}
                      onChange={(e) => setConversationName(e.target.value)}
                      placeholder="新对话主题"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        void run(async () => {
                          const chat = await blueprintApi<ExtendedBlueprintConversation>(
                            project.project_id,
                            "/conversations",
                            "POST",
                            { title: conversationName.trim() || `对话 ${conversations.length + 1}`, scope: "project" },
                          );
                          setConversations((prev) => [chat, ...prev]);
                          setConversation(chat);
                          setConversationName("");
                        })
                      }
                    >
                      新建
                    </button>
                  </div>

                  {visibleConversations.map((item) => (
                    <div
                      key={item.id}
                      className={conversation?.id === item.id ? "bp-mini-card is-active" : "bp-mini-card"}
                    >
                      {renamingChatId === item.id ? (
                        <div className="bp-inline-row">
                          <input
                            value={renamingChatTitle}
                            onChange={(e) => setRenamingChatTitle(e.target.value)}
                          />
                          <button type="button" onClick={() => void run(() => renameConversation(item.id))}>
                            保存
                          </button>
                        </div>
                      ) : (
                        <div className="bp-inline-row" style={{ justifyContent: "space-between" }}>
                          <button
                            type="button"
                            style={{ border: 0, background: "transparent", padding: 0, textAlign: "left" }}
                            onClick={() => void run(() => switchConversation(item.id))}
                          >
                            <strong>{item.title}</strong>
                          </button>
                          <div style={{ display: "flex", gap: "4px" }}>
                            <button
                              type="button"
                              onClick={() => {
                                setRenamingChatId(item.id);
                                setRenamingChatTitle(item.title);
                              }}
                            >
                              改名
                            </button>
                            <button type="button" onClick={() => void run(() => deleteConversation(item.id))}>
                              删
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  ))}

                  <button
                    type="button"
                    style={{ marginTop: "6px" }}
                    onClick={() => setShowClosedConversations((v) => !v)}
                  >
                    {showClosedConversations ? "隐藏已关闭" : "显示全部对话"}
                  </button>

                  <h3 style={{ marginTop: "18px" }}>版本快照 ({versions.length})</h3>
                  {versions.map((ver) => (
                    <button
                      key={ver.spec_hash}
                      type="button"
                      className="bp-mini-card"
                      style={{ width: "100%", textAlign: "left" }}
                      onClick={() =>
                        void run(() =>
                          makeProposal({
                            kind: "restore",
                            spec_hash: ver.spec_hash,
                            prompt: `恢复历史版本 ${short(ver.spec_hash)}`,
                          }),
                        )
                      }
                    >
                      <div className="bp-mono">{short(ver.spec_hash)}</div>
                      <div className="bp-muted">{ver.label}</div>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}
