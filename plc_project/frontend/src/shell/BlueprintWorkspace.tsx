import { useEffect, useMemo, useRef, useState } from "react";
import { type Connection } from "@xyflow/react";
import { GATEWAY_BASE, GatewayError, requestPlc } from "../lib/plcGateway";
import type { CanvasStateData } from "../canvas/types";
import { createProject as createCanvasProject } from "../state/projects";
import type { TiaImportFile } from "../state/tiaXmlImport";
import {
  STATION_API,
  blueprintApi,
  parseGatewayDetail,
  type BlueprintConversation,
  type BlueprintDiagnostic,
  type BlueprintProject,
  type BlueprintProposal,
  type BlueprintRecord,
  type BlueprintStation,
  type BlueprintView,
  type ClarifyCandidate,
  type GraphDiffSummary,
  type ImportedObjectState,
  type StationLink,
  type StationPort,
  type Version,
} from "../state/stationWorkspace";
import { BlueprintCanvas } from "./BlueprintCanvas";
import { BlueprintDeliveryPanel, type ExtendedNativeJob } from "./BlueprintDeliveryPanel";
import { BlueprintImportModal, type ImportableProjectItem } from "./BlueprintImportModal";
import {
  BlueprintReplayPanel,
  type ReplayComparePayload,
  type ReplayProviderRef,
} from "./BlueprintReplayPanel";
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
    const isRestored = item.restored || executableStations.has(item.id) || executableStations.has(item.name);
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
  if (source === "kuka") return "导入 KUKA · 已恢复执行规格";
  if (source === "yaml") return "导入 YAML · 已恢复执行规格";
  if (source === "tia") return "导入 TIA / XML 工程";
  return "新建工程";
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

  const [prompt, setPrompt] = useState(initialPrompt);
  const [newName, setNewName] = useState("");
  const [firstPrompt, setFirstPrompt] = useState(initialPrompt);
  const [renamingProjectId, setRenamingProjectId] = useState<string | null>(null);
  const [renamingProjectName, setRenamingProjectName] = useState("");
  const [importModalOpen, setImportModalOpen] = useState(false);

  const [conversationName, setConversationName] = useState("");
  const [conversationScope, setConversationScope] = useState("project");
  const [showClosedConversations, setShowClosedConversations] = useState(false);
  const [renamingChatId, setRenamingChatId] = useState<string | null>(null);
  const [renamingChatTitle, setRenamingChatTitle] = useState("");

  // 站内步骤与守卫编辑
  const [field, setField] = useState("stable_ms");
  const [fieldValue, setFieldValue] = useState("500");
  const [newStepNumber, setNewStepNumber] = useState("");
  const [newStepName, setNewStepName] = useState("");
  const [newStepWait, setNewStepWait] = useState("");
  const [newStepAfter, setNewStepAfter] = useState("");
  const [guardsText, setGuardsText] = useState("[]");

  // 站间端口、连线与握手编辑
  const [linkName, setLinkName] = useState("");
  const [relationFilter, setRelationFilter] = useState("");
  const [sourceStationFilter, setSourceStationFilter] = useState("");
  const [targetStationFilter, setTargetStationFilter] = useState("");
  const [newPortName, setNewPortName] = useState("");
  const [newPortDir, setNewPortDir] = useState<"in" | "out">("out");
  const [newPortType, setNewPortType] = useState("Bool");
  const [newPortCategory, setNewPortCategory] = useState("command");
  const [newPortLabel, setNewPortLabel] = useState("");

  const [editLinkId, setEditLinkId] = useState("");
  const [editLinkSource, setEditLinkSource] = useState("");
  const [editLinkTarget, setEditLinkTarget] = useState("");
  const [editLinkRelation, setEditLinkRelation] = useState("");
  const [editLinkRole, setEditLinkRole] = useState<StationLink["role"]>("request");
  const [selectedInterface, setSelectedInterface] = useState<string | null>(null);

  const [handshakeId, setHandshakeId] = useState("");
  const [handshakeHold, setHandshakeHold] = useState("until_ack");
  const [handshakeReset, setHandshakeReset] = useState("after_ack");
  const [handshakeAckReset, setHandshakeAckReset] = useState("after_request_low");
  const [handshakeNextAccept, setHandshakeNextAccept] = useState("after_ack_low");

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
  const [candidatesByChat, setCandidatesByChat] = useState<
    Record<string, ClarifyCandidate[]>
  >({});

  const [versions, setVersions] = useState<Version[]>([]);
  const [jobs, setJobs] = useState<ExtendedNativeJob[]>([]);
  const [tab, setTab] = useState<"blueprint" | "replay" | "delivery">("blueprint");
  const [replays, setReplays] = useState<ReplayComparePayload | null>(null);
  const [scanIndex, setScanIndex] = useState(0);
  const [relayoutSignal, setRelayoutSignal] = useState(0);
  const [showSource, setShowSource] = useState(false);
  const [sourceFile, setSourceFile] = useState("");
  const initialized = useRef(false);

  const activeProject = project?.project_id || "";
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
  const selectedOverviewStation = graphProject.stations.find(
    (item) => item.station === (view.selected_station || view.station),
  );
  const currentStep = currentStation?.steps.find((item) => item.step === view.selected_step);
  const selectedLinkEntry = view.selected_link
    ? Object.entries(graphProject.links || {}).find(([id]) => id === view.selected_link)
    : undefined;
  const trace = replays?.after.trace[scanIndex] || null;
  const activeJob = jobs.find((item) => item.state === "running");
  const activeCandidates = conversation ? candidatesByChat[conversation.id] || [] : [];

  useEffect(() => {
    if (currentStation) {
      setGuardsText(JSON.stringify(currentStation.guards || [], null, 2));
    }
  }, [currentStation?.station, currentStation?.guards]);

  useEffect(() => {
    if (selectedLinkEntry) {
      const [id, link] = selectedLinkEntry;
      setEditLinkId(id);
      setEditLinkSource(link.source);
      setEditLinkTarget(link.target);
      setEditLinkRelation(link.relation);
      setEditLinkRole(link.role);
      const matchedHs = Object.entries(graphProject.handshakes || {}).find(
        ([, hs]) => hs.relation === link.relation || hs.request === id || hs.ack === id,
      );
      if (matchedHs) {
        const [hsKey, hs] = matchedHs;
        setHandshakeId(hsKey);
        setHandshakeHold(hs.request_hold || "until_ack");
        setHandshakeReset(hs.request_reset || "after_ack");
        setHandshakeAckReset(hs.ack_reset || "after_request_low");
        setHandshakeNextAccept(hs.next_accept || "after_ack_low");
      }
    }
  }, [view.selected_link, graphProject.links, graphProject.handshakes]);

  // 键盘返回上层（B-03）
  useEffect(() => {
    if (!project) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (importModalOpen) return;
      const target = event.target as HTMLElement | null;
      const isEditing =
        target?.tagName === "INPUT" ||
        target?.tagName === "TEXTAREA" ||
        target?.tagName === "SELECT";
      if ((event.altKey && event.key === "ArrowLeft") || (!isEditing && event.key === "Escape" && view.level === "station")) {
        event.preventDefault();
        backView();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [project, importModalOpen, view, viewHistory]);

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

  function formatScopeLabel(scope: BlueprintConversation["scope"]): string {
    if (!scope) return "项目";
    if (typeof scope === "string") return scope;
    if (scope.station && scope.step !== undefined) return `${scope.station}:${scope.step}`;
    return scope.station || scope.link_id || scope.level || "项目";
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

  async function open(projectId: string) {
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
    localStorage.setItem(LAST_PROJECT, projectId);
    const restoredDraft = await latestDraft(projectId, active);
    setProposal(restoredDraft);
    if (active.candidates?.length) {
      setCandidatesByChat((prev) => ({ ...prev, [active.id]: active.candidates! }));
    }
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
      void blueprintApi(project.project_id, "/view", "PUT", { view }).catch((caught) =>
        setError(String(caught)),
      );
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
      const isDouble = reference.startsWith("Interface:");
      const num = reference.slice("Interface:".length);
      const title = graphProject.locations?.[num] || `位置 ${num}`;
      setSelectedInterface(num);
      const sigNames = Object.entries(graphProject.signals || {})
        .filter(([, sig]) => sig.station === Number(num))
        .map(([sigName]) => sigName);
      const ownerStations = new Set<string>();
      for (const sigName of sigNames) {
        const refEntry = graphProject.references?.[`IO.${sigName}`];
        if (refEntry) {
          if (refEntry.provider && graphProject.stations.some((s) => s.station === refEntry.provider)) {
            ownerStations.add(refEntry.provider);
          }
          for (const use of refEntry.uses || []) ownerStations.add(use.station);
        }
      }
      if (!ownerStations.size && graphProject.stations.length === 1) {
        ownerStations.add(graphProject.stations[0].station);
      }
      const ownerList = Array.from(ownerStations);
      if (ownerList.length === 1) {
        setView((prev) => ({
          ...prev,
          level: "project",
          station: undefined,
          selected_station: ownerList[0],
          selected_link: undefined,
        }));
      }
      const ownerText = ownerList.length
        ? ownerList.map((sid) => {
            const st = graphProject.stations.find((item) => item.station === sid);
            return st ? `${st.station}（${st.name}）` : sid;
          }).join("、")
        : "可执行工站";
      setNotice(
        isDouble
          ? `「${title}」（位置 ${num}）属于物理工位 / 外部接口，仅提供硬件 IO 信号，本身没有独立执行步序；其控制逻辑位于可执行工站 ${ownerText}，请在下方属性区点击进入对应工站或双击 ${ownerList[0] || "可执行工站"}。`
          : `已选中外部接口「${title}」（位置 ${num}），包含 ${sigNames.length} 个待绑定 IO 信号，由 ${ownerText} 统一调度。`,
      );
      return;
    }
    if (reference.startsWith("Host:") || reference.startsWith("Host.")) {
      const hostOwner = graphProject.host?.owner_station || graphProject.stations[0]?.station;
      setSelectedInterface("host");
      if (hostOwner) {
        setView((prev) => ({ ...prev, level: "project", station: undefined, selected_station: hostOwner }));
      }
      setNotice(
        `上位机接口（HOST）属于外部接口节点，没有独立执行步序；状态汇总由 ${hostOwner || "主控工站"} 负责。`,
      );
      return;
    }
    if (reference.startsWith("Param.")) {
      const paramName = reference.slice("Param.".length);
      const uses = graphProject.references?.[reference]?.uses || [];
      setNotice(
        uses.length
          ? `${reference} 在 ${uses.map((u) => `${u.station} 步 ${u.step}`).join("、")} 中使用`
          : `参数 ${paramName} 由上位机下发`,
      );
      return;
    }
    if (reference.startsWith("IO.")) {
      const name = reference.slice(3);
      const signal = graphProject.signals[name];
      if (signal) {
        setOriginView(view);
        setViewHistory((previous) => [...previous, view]);
        if (signal.station !== undefined) setSelectedInterface(String(signal.station));
        setView({ ...view, level: "project", station: undefined });
        setNotice(
          `${name} 来自 ${graphProject.locations?.[String(signal.station)] || "外部接口"} · ${signal.label || name}；现场 IO 待绑定`,
        );
      }
    }
  }

  /** 在总图定位指定端口（仅展开相关折叠区域，不跳入工站丢失总览上下文，G-02 / AC-05）。 */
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
    const name = newName.trim() || "新建蓝图工程";
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name,
      source: "blank",
    });
    await list();
    const { loaded, active } = await open(created.project_id);
    setNewName("");
    const craft = firstPrompt.trim();
    if (craft) {
      await makeProposalFor(
        loaded,
        active,
        { kind: "create_stations", prompt: craft },
      );
      setFirstPrompt("");
    }
  }

  async function importKuka(projectName: string) {
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name: projectName,
      source: "kuka",
    });
    await list();
    await open(created.project_id);
  }

  async function importYaml(projectName: string, files: Record<string, string>) {
    const created = await api<ExtendedBlueprintRecord>("/projects", {
      name: projectName,
      source: "yaml",
      files,
    });
    await list();
    await open(created.project_id);
  }

  async function attachExisting(projectId: string) {
    await blueprintApi(projectId, "/attach", "POST", {});
    await list();
    await open(projectId);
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
      await open(created.project_id);
    } catch (caught) {
      if (caught instanceof GatewayError && (caught.status === 404 || caught.status === 405 || caught.status === 422)) {
        const created = await createCanvasProject(projectName, canvas);
        if (!created) throw new Error("创建 TIA 工程失败");
        await blueprintApi(created.id, "/attach", "POST", {});
        await list();
        await open(created.id);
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

  async function importYamlIntoCurrent(items: FileList | null) {
    if (!items || !project) return;
    const files: Record<string, string> = {};
    for (const item of Array.from(items)) {
      const key =
        item.name === "cell.yaml" || item.name === "af-driver-registry.yaml"
          ? item.name
          : `stations/${item.name}`;
      files[key] = await item.text();
    }
    await makeProposal({
      kind: "import_files",
      files,
      prompt: "导入已核对的 AF 工站执行规格",
    });
  }

  async function switchConversation(id: string) {
    if (!project) return;
    const selected = conversations.find((item) => item.id === id);
    if (!selected) return;
    sessionStorage.setItem(`af-blueprint-chat-${project.project_id}`, id);
    setConversation(selected);
    setProposal(null);
    setConflict(null);
    setRebasedFrom(null);
    setRebaseReviewed(false);
    setView((prev) => applyScopeToView(selected.scope, prev));
    const draft = await latestDraft(project.project_id, selected);
    setProposal(draft);
    if (selected.candidates?.length) {
      setCandidatesByChat((prev) => ({ ...prev, [selected.id]: selected.candidates! }));
    }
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

  async function toggleCloseConversation(chat: ExtendedBlueprintConversation) {
    if (!project) return;
    const nextClosed = !(chat.closed || chat.status === "closed");
    await blueprintApi(project.project_id, `/conversations/${chat.id}`, "PATCH", {
      closed: nextClosed,
      status: nextClosed ? "closed" : "open",
    }).catch(() => null);
    setConversations((prev) =>
      prev.map((c) =>
        c.id === chat.id ? { ...c, closed: nextClosed, status: nextClosed ? "closed" : "open" } : c,
      ),
    );
    if (conversation?.id === chat.id && nextClosed) {
      const nextOpen = conversations.find(
        (c) => c.id !== chat.id && !c.closed && c.status !== "closed",
      );
      if (nextOpen) await switchConversation(nextOpen.id);
    }
  }

  async function deleteConversation(cid: string) {
    if (!project) return;
    await blueprintApi(project.project_id, `/conversations/${cid}`, "DELETE", {});
    const remaining = conversations.filter((c) => c.id !== cid);
    setConversations(remaining);
    setCandidatesByChat((prev) => {
      const next = { ...prev };
      delete next[cid];
      return next;
    });
    if (conversation?.id === cid) {
      if (remaining.length > 0) {
        await switchConversation(remaining[0].id);
      } else {
        const created = await blueprintApi<ExtendedBlueprintConversation>(
          project.project_id,
          "/conversations",
          "POST",
          { title: "工程对话", scope: "project" },
        );
        setConversations([created]);
        setConversation(created);
        setProposal(null);
      }
    }
  }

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
    setTab("blueprint");
    setNotice("候选变更已投影到蓝图，请检查差异与回放后应用");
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
            kind: "step",
            prompt,
            station: view.level === "station" ? view.station : undefined,
            step: view.level === "station" ? view.selected_step : undefined,
          };
      await makeProposal(operation);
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

  function submitInsertStep() {
    if (!currentStation) return;
    void run(async () => {
      const stepNum = Number(newStepNumber);
      if (!Number.isInteger(stepNum) || stepNum < 0) {
        throw new Error("请输入有效的非负整数步号");
      }
      if (!newStepName.trim()) {
        throw new Error("请输入新步骤名称");
      }
      const afterNum = newStepAfter.trim() ? Number(newStepAfter) : undefined;
      await makeProposal({
        kind: "insert_step",
        station: currentStation.station,
        ...(afterNum !== undefined && Number.isInteger(afterNum) ? { after_step: afterNum } : {}),
        new_step: {
          step: stepNum,
          name: newStepName.trim(),
          ...(newStepWait.trim() ? { wait: newStepWait.trim() } : {}),
        },
        prompt: `在 ${currentStation.station} 插入步骤 ${stepNum}（${newStepName.trim()}）`,
      });
      setNewStepNumber("");
      setNewStepName("");
      setNewStepWait("");
      setNewStepAfter("");
    });
  }

  function submitDeleteStep() {
    if (!currentStation || !currentStep) return;
    void run(async () => {
      await makeProposal({
        kind: "delete_step",
        station: currentStation.station,
        step: currentStep.step,
        prompt: `删除 ${currentStation.station} 步骤 ${currentStep.step}`,
      });
    });
  }

  function submitEditGuards() {
    if (!currentStation) return;
    void run(async () => {
      const parsed = JSON.parse(guardsText);
      if (!Array.isArray(parsed)) throw new Error("guards 必须是 JSON 数组");
      await makeProposal({
        kind: "edit_guards",
        station: currentStation.station,
        guards: parsed,
        prompt: `更新 ${currentStation.station} 站级守卫条件`,
      });
    });
  }

  function submitAddPort(stationId: string) {
    if (!newPortName.trim()) {
      setError("请输入端口名称");
      return;
    }
    void run(async () => {
      await makeProposal({
        kind: "edit_port",
        action: "add",
        station: stationId,
        port: newPortName.trim(),
        spec: {
          direction: newPortDir,
          type: newPortType,
          category: newPortCategory,
          label: newPortLabel.trim() || newPortName.trim(),
        },
        prompt: `为 ${stationId} 添加端口 ${newPortName.trim()}`,
      });
      setNewPortName("");
      setNewPortLabel("");
    });
  }

  function submitDeletePort(stationId: string, portName: string) {
    void run(async () => {
      await makeProposal({
        kind: "edit_port",
        action: "delete",
        station: stationId,
        port: portName,
        prompt: `删除 ${stationId} 端口 ${portName}`,
      });
    });
  }

  function submitSaveLink() {
    if (!editLinkId.trim() || !editLinkSource.trim() || !editLinkTarget.trim()) {
      setError("请填写完整的连线标识、源端口与目标端口");
      return;
    }
    void run(async () => {
      await makeProposal({
        kind: "link",
        id: editLinkId.trim(),
        source: editLinkSource.trim(),
        target: editLinkTarget.trim(),
        relation: editLinkRelation.trim() || "工站协作",
        role: editLinkRole,
        prompt: `保存站间连线 ${editLinkId.trim()}（${editLinkSource.trim()} → ${editLinkTarget.trim()}）`,
      });
    });
  }

  function submitDeleteLink(linkId: string) {
    void run(async () => {
      await makeProposal({
        kind: "delete_link",
        id: linkId,
        prompt: `删除站间连线 ${linkId}`,
      });
    });
  }

  function submitHandshakeUpdate() {
    if (!handshakeId.trim()) {
      setError("请选择或输入握手关系名称");
      return;
    }
    void run(async () => {
      await makeProposal({
        kind: "edit_handshake",
        id: handshakeId.trim(),
        changes: {
          request_hold: handshakeHold,
          request_reset: handshakeReset,
          ack_reset: handshakeAckReset,
          next_accept: handshakeNextAccept,
        },
        prompt: `确认握手 ${handshakeId.trim()} 保持与复位时序`,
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
        const id = linkName.trim() || `Link_${Date.now().toString(36)}`;
        await makeProposal({
          kind: "link",
          id,
          source: `${source}.${connection.sourceHandle}`,
          target: `${target}.${connection.targetHandle}`,
          relation: linkName.trim() || "工站协作",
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
      await open(project.project_id);
      setNotice("提案已应用为新版本，所有对话读取同一工程规格");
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
    setConversations((prev) =>
      prev.map((c) =>
        c.id === conversation.id
          ? { ...c, drafts: (c.drafts || []).filter((d) => d !== discardedId) }
          : c,
      ),
    );
    setConversation((prev) =>
      prev
        ? { ...prev, drafts: (prev.drafts || []).filter((d) => d !== discardedId) }
        : prev,
    );
    setNotice("提案已关闭，未改动已保存版本");
  }

  async function build(targetSpecHash: string) {
    if (!project || !targetSpecHash) return;
    const job = await blueprintApi<ExtendedNativeJob>(project.project_id, "/native", "POST", {
      expected_hash: targetSpecHash,
      spec_hash: targetSpecHash,
    });
    setJobs((previous) => [job, ...previous]);
    setTab("delivery");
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

  if (!project) {
    return (
      <div className="bp-root bp-home" data-ui="blueprint-home">
        <header>
          <button type="button" onClick={onBack}>
            ← 返回
          </button>
          <span>AF-PLC / 项目蓝图</span>
        </header>
        {error && (
          <p className="bp-error" role="alert">
            {error}
          </p>
        )}
        <div className="bp-home__content">
          <small>PROJECT BLUEPRINT</small>
          <h1>从项目开始编排工站</h1>
          <p>
            新建工程先取得独立身份并可直接生成首份工艺草案；导入已有工站、YAML 或 TIA 工程后，在同一工作区审查蓝图、回放与版本。
          </p>

          <div
            style={{
              display: "grid",
              gap: "12px",
              maxWidth: "560px",
              padding: "16px",
              border: "1px solid var(--bp-line)",
              background: "#fffefa",
            }}
          >
            <label>
              项目名称
              <input
                value={newName}
                onChange={(event) => setNewName(event.target.value)}
                placeholder="例如：双站工件交接"
              />
            </label>
            <label>
              首段工艺描述（可选，创建后立即生成首份草案）
              <textarea
                rows={3}
                value={firstPrompt}
                onChange={(event) => setFirstPrompt(event.target.value)}
                placeholder="例如：上料站发出就绪后，加工站接收任务并回执"
              />
            </label>
            <div className="bp-home__actions" style={{ margin: "4px 0 0" }}>
              <button
                type="button"
                className="bp-primary"
                disabled={busy}
                onClick={() => void run(createBlankProject)}
              >
                新建项目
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

          <h2 style={{ marginTop: "36px" }}>最近项目</h2>
          <div className="bp-home__projects">
            {projects.map((item) => (
              <div
                key={item.id}
                style={{
                  border: "1px solid var(--bp-line)",
                  background: "#fffefa",
                  padding: "10px",
                  display: "flex",
                  flexDirection: "column",
                  gap: "8px",
                  justifyContent: "space-between",
                }}
              >
                {renamingProjectId === item.id ? (
                  <div style={{ display: "flex", gap: "6px" }}>
                    <input
                      aria-label="重命名项目"
                      value={renamingProjectName}
                      onChange={(e) => setRenamingProjectName(e.target.value)}
                      style={{ flex: 1 }}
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
                    style={{ border: 0, padding: 0, minHeight: "64px" }}
                    onClick={() => void run(() => open(item.id))}
                  >
                    <strong>{item.name}</strong>
                    <span>
                      {sourceLabel(item.source)} · {short(item.spec_hash)}
                    </span>
                  </button>
                )}
                <div style={{ display: "flex", gap: "6px", justifyContent: "flex-end" }}>
                  <button
                    type="button"
                    style={{ fontSize: "11px", padding: "3px 8px" }}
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
                    style={{ fontSize: "11px", padding: "3px 8px", color: "#8d3c2e" }}
                    disabled={busy}
                    onClick={() => void run(() => deleteProject(item.id))}
                  >
                    删除
                  </button>
                </div>
              </div>
            ))}
            {!projects.length && <p>还没有蓝图项目。</p>}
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

  const objectStateSummary = deriveObjectStates(project);
  const allStationIds = graphProject.stations.map((s) => s.station);
  const relationEntries = Object.entries(graphProject.links || {}).filter(([name, link]) => {
    const srcStation = link.source.split(".")[0];
    const dstStation = link.target.split(".")[0];
    if (sourceStationFilter && srcStation !== sourceStationFilter) return false;
    if (targetStationFilter && dstStation !== targetStationFilter) return false;
    return `${name} ${link.relation} ${link.source} ${link.target}`
      .toLowerCase()
      .includes(relationFilter.toLowerCase());
  });
  const referenceEntries = Object.entries(graphProject.references || {}).filter(([name, item]) => {
    if (sourceStationFilter && !item.provider.includes(sourceStationFilter)) return false;
    if (targetStationFilter && !item.uses.some((u) => u.station === targetStationFilter))
      return false;
    return `${name} ${item.provider} ${item.uses.map((use) => use.station).join(" ")}`
      .toLowerCase()
      .includes(relationFilter.toLowerCase());
  });

  const visibleConversations = conversations.filter((c) =>
    showClosedConversations ? true : !(c.closed || c.status === "closed"),
  );
  const closedCount = conversations.filter((c) => c.closed || c.status === "closed").length;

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
          ← 项目
        </button>
        <div>
          <small>{sourceLabel(project.source)}</small>
          <h1>{project.name}</h1>
        </div>
        <span className="bp-version">
          版本 {short(project.spec_hash)}
          {proposal ? ` → 候选 ${short(proposal.candidate_hash)}` : ""}
        </span>
        {onLegacy && (
          <button type="button" onClick={onLegacy}>
            旧版工具
          </button>
        )}
      </header>

      {(objectStateSummary.restored.length > 0 ||
        objectStateSummary.pending.length > 0 ||
        project.pending_relations.length > 0) && (
        <div
          className="bp-pending"
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: "12px",
            alignItems: "center",
            borderBottom: "1px solid var(--bp-line)",
          }}
        >
          <span>来源：{project.source}</span>
          {objectStateSummary.restored.length > 0 && (
            <span>
              已恢复可执行对象（{objectStateSummary.restored.length}）：
              {objectStateSummary.restored.map((o) => o.name).join("、")}
            </span>
          )}
          {objectStateSummary.pending.length > 0 && (
            <span style={{ color: "#825221" }}>
              未恢复待确认对象（{objectStateSummary.pending.length}，只读）：
              {objectStateSummary.pending.map((o) => o.name).join("、")}
            </span>
          )}
          {project.pending_relations.length > 0 && (
            <span>待确认关系：{project.pending_relations.join("；")}</span>
          )}
        </div>
      )}

      {error && (
        <div className="bp-error" role="alert">
          {error}
          {diagnostics.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "4px" }}>
              {diagnostics.map((diag, index) => (
                <button
                  key={index}
                  type="button"
                  style={{ fontSize: "11px", padding: "2px 6px" }}
                  onClick={() => {
                    setView((prev) => focusDiagnosticView(prev, graphProject, diag));
                    setTab("blueprint");
                  }}
                >
                  定位：{diag.station || "总图"}
                  {diag.step !== undefined ? ` / 步骤 ${diag.step}` : ""}
                  {diag.port ? ` · 端口 ${diag.port}` : ""}
                  {diag.link_id ? ` · 连线 ${diag.link_id}` : ""} — {diag.message}
                </button>
              ))}
            </div>
          )}
          <button type="button" onClick={() => setError("")}>
            ×
          </button>
        </div>
      )}

      {notice && (
        <div className="bp-notice" role="status">
          {notice}
        </div>
      )}

      <div className="bp-body">
        <aside className="bp-sidebar">
          <div className="bp-sidebar__title">
            对话{" "}
            <button
              type="button"
              aria-label="新建对话"
              onClick={() =>
                void run(async () => {
                  const targetScope =
                    conversationScope === "current"
                      ? view.level === "station" && view.station
                        ? view.station
                        : "project"
                      : conversationScope;
                  const chat = await blueprintApi<ExtendedBlueprintConversation>(
                    activeProject,
                    "/conversations",
                    "POST",
                    {
                      title: conversationName.trim() || `对话 ${conversations.length + 1}`,
                      scope: targetScope,
                    },
                  );
                  setConversations((previous) => [chat, ...previous]);
                  setConversation(chat);
                  setProposal(null);
                  setConflict(null);
                  setRebasedFrom(null);
                  setConversationName("");
                })
              }
            >
              ＋
            </button>
          </div>

          <input
            aria-label="新对话名称"
            value={conversationName}
            onChange={(event) => setConversationName(event.target.value)}
            placeholder="例如：换电 / 故障恢复"
          />
          <select
            aria-label="新对话范围"
            value={conversationScope}
            onChange={(event) => setConversationScope(event.target.value)}
            style={{ width: "100%", marginBottom: "8px", fontSize: "11px" }}
          >
            <option value="project">范围：项目总图</option>
            {allStationIds.map((sid) => (
              <option key={sid} value={sid}>
                范围：工站 {sid}
              </option>
            ))}
          </select>

          {visibleConversations.map((item) => {
            const isClosed = Boolean(item.closed || item.status === "closed");
            return (
              <div
                key={item.id}
                style={{
                  border:
                    conversation?.id === item.id
                      ? "1px solid var(--bp-green)"
                      : "1px solid var(--bp-line)",
                  background: conversation?.id === item.id ? "var(--bp-wash)" : "#fffefa",
                  marginBottom: "6px",
                  padding: "5px",
                }}
              >
                {renamingChatId === item.id ? (
                  <div style={{ display: "flex", gap: "4px" }}>
                    <input
                      aria-label="编辑对话名称"
                      value={renamingChatTitle}
                      onChange={(e) => setRenamingChatTitle(e.target.value)}
                      style={{ margin: 0, padding: "3px 5px", fontSize: "11px" }}
                    />
                    <button
                      type="button"
                      style={{ fontSize: "10px", padding: "2px 6px" }}
                      onClick={() => void run(() => renameConversation(item.id))}
                    >
                      保存
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="bp-chat-button"
                    style={{ border: 0, margin: 0, padding: "2px", background: "transparent" }}
                    aria-current={conversation?.id === item.id}
                    onClick={() => void run(() => switchConversation(item.id))}
                  >
                    <strong>
                      {item.title}
                      {isClosed ? "（已关闭）" : ""}
                    </strong>
                    <span>
                      范围 {formatScopeLabel(item.scope)} · {item.drafts?.length || 0} 份草稿
                    </span>
                  </button>
                )}
                <div style={{ display: "flex", gap: "4px", marginTop: "4px", flexWrap: "wrap" }}>
                  <button
                    type="button"
                    style={{ fontSize: "10px", padding: "1px 5px" }}
                    onClick={() => {
                      setRenamingChatId(item.id);
                      setRenamingChatTitle(item.title);
                    }}
                  >
                    重命名
                  </button>
                  <button
                    type="button"
                    style={{ fontSize: "10px", padding: "1px 5px" }}
                    onClick={() => void run(() => toggleCloseConversation(item))}
                  >
                    {isClosed ? "恢复" : "关闭"}
                  </button>
                  <button
                    type="button"
                    style={{ fontSize: "10px", padding: "1px 5px", color: "#8d3c2e" }}
                    onClick={() => void run(() => deleteConversation(item.id))}
                  >
                    删除
                  </button>
                </div>
              </div>
            );
          })}

          {closedCount > 0 && (
            <button
              type="button"
              style={{ width: "100%", fontSize: "11px", marginBottom: "8px" }}
              onClick={() => setShowClosedConversations((v) => !v)}
            >
              {showClosedConversations
                ? "隐藏已关闭对话"
                : `显示已关闭对话 (${closedCount})`}
            </button>
          )}

          <div className="bp-sidebar__title">工程</div>
          <button
            type="button"
            className="bp-chat-button"
            aria-current={view.level === "project"}
            onClick={returnToProjectOverview}
          >
            项目总图
          </button>
          {graphProject.stations.map((item) => (
            <button
              type="button"
              className="bp-chat-button"
              key={item.station}
              aria-current={view.level === "station" && view.station === item.station}
              onClick={() => enter(item.station)}
            >
              {item.station} · {item.name}
            </button>
          ))}

          <details>
            <summary>版本 · {versions.length}</summary>
            {versions.map((item) => (
              <button
                type="button"
                className="bp-chat-button"
                key={item.spec_hash}
                onClick={() =>
                  void run(() =>
                    makeProposal({
                      kind: "restore",
                      spec_hash: item.spec_hash,
                      prompt: `恢复版本 ${short(item.spec_hash)}`,
                    }),
                  )
                }
              >
                {short(item.spec_hash)} · {item.label}
              </button>
            ))}
          </details>
        </aside>

        <main className="bp-main">
          <nav className="bp-tabs" aria-label="工作区视图">
            <button
              type="button"
              aria-current={tab === "blueprint"}
              onClick={() => setTab("blueprint")}
            >
              蓝图
            </button>
            <button type="button" aria-current={tab === "replay"} onClick={() => setTab("replay")}>
              回放
            </button>
            <button
              type="button"
              aria-current={tab === "delivery"}
              onClick={() => setTab("delivery")}
            >
              交付
            </button>
          </nav>

          {tab === "blueprint" && (
            <>
              <div className="bp-toolbar">
                <div>
                  <nav aria-label="蓝图层级面包屑" style={{ display: "flex", gap: "6px", alignItems: "center", fontSize: "12px" }}>
                    <button
                      type="button"
                      style={{ padding: "2px 6px", fontSize: "11px" }}
                      onClick={returnToProjectOverview}
                    >
                      项目总图
                    </button>
                    {view.level === "station" && view.station && (
                      <>
                        <span>/</span>
                        <button
                          type="button"
                          style={{ padding: "2px 6px", fontSize: "11px" }}
                          onClick={() =>
                            setView((prev) => ({
                              ...prev,
                              level: "station",
                              station: view.station,
                              selected_step: undefined,
                            }))
                          }
                        >
                          {view.station}
                        </button>
                      </>
                    )}
                    {view.level === "station" && view.selected_step !== undefined && (
                      <>
                        <span>/</span>
                        <span>Step {view.selected_step}</span>
                      </>
                    )}
                  </nav>
                  <h2>
                    {view.level === "station"
                      ? currentStation?.name || "工站"
                      : "工站与协作关系"}
                  </h2>
                </div>
                {originView && (
                  <button
                    type="button"
                    onClick={() => {
                      setView(originView);
                      setOriginView(null);
                    }}
                  >
                    回到原处
                  </button>
                )}
                {view.level === "station" && (
                  <button type="button" onClick={backView}>
                    返回上层
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setRelayoutSignal((n) => n + 1);
                    setNotice("已触发重新布局（不影响执行规格或源码指纹）");
                  }}
                >
                  重新布局
                </button>
                <button type="button" onClick={() => setShowSource((value) => !value)}>
                  {showSource ? "收起规格" : "查看规格"}
                </button>
              </div>

              {project.source === "tia" && !project.spec_hash && (
                <label className="bp-file-button" style={{ alignSelf: "flex-start", marginBottom: "10px" }}>
                  导入已核对的可执行工站 YAML
                  <input
                    type="file"
                    accept=".yaml,.yml"
                    multiple
                    onChange={(event) => {
                      const items = event.target.files;
                      void run(() => importYamlIntoCurrent(items));
                      event.target.value = "";
                    }}
                  />
                </label>
              )}

              {view.level === "project" && (
                <div className="bp-regions">
                  {Array.from(
                    new Set(graphProject.stations.map((item) => item.region).filter(Boolean)),
                  ).map((region) => (
                    <button
                      type="button"
                      key={region}
                      onClick={() =>
                        setView({
                          ...view,
                          collapsed: view.collapsed?.includes(region!)
                            ? view.collapsed.filter((item) => item !== region)
                            : [...(view.collapsed || []), region!],
                        })
                      }
                    >
                      {view.collapsed?.includes(region!) ? "展开" : "折叠"} {region}
                    </button>
                  ))}
                </div>
              )}

              {view.level === "station" && currentStation && (
                <div className="bp-regions">
                  {Object.keys(currentStation.sequences || {}).map((name) => {
                    const key = `${currentStation.station}:${name}`;
                    return (
                      <button
                        type="button"
                        key={key}
                        onClick={() =>
                          setView({
                            ...view,
                            collapsed: view.collapsed?.includes(key)
                              ? view.collapsed.filter((item) => item !== key)
                              : [...(view.collapsed || []), key],
                          })
                        }
                      >
                        {view.collapsed?.includes(key) ? "展开" : "折叠"} {name}
                      </button>
                    );
                  })}
                </div>
              )}

              {graphProject.stations.length ? (
                <BlueprintCanvas
                  {...(canvasProps as React.ComponentProps<typeof BlueprintCanvas>)}
                />
              ) : (
                <div className="bp-empty">
                  {project.source === "tia"
                    ? "当前 TIA 对象尚未还原为可执行工站规格。请点击上方导入经核对的可执行工站 YAML。"
                    : "空白项目已创建。描述至少两个执行工站与交接关系，生成首份可编译规格。"}
                </div>
              )}

              {view.level === "project" ? (
                <>
                  {selectedInterface && (
                    <section className="bp-inspector" aria-label="外部接口与物理工位详情">
                      <h3>
                        {selectedInterface === "host"
                          ? "上位机接口 · HOST"
                          : `外部接口 · ${graphProject.locations?.[selectedInterface] || `位置 ${selectedInterface}`}`}
                      </h3>
                      <p style={{ margin: 0, fontSize: "12px", width: "100%" }}>
                        该节点为外部接口 / 物理工位，仅提供硬件信号与状态接口，没有独立执行步序（仅带「进入步序 →」的可执行工站支持双击进入）。
                      </p>
                      {selectedInterface !== "host" && (
                        <div style={{ width: "100%", display: "flex", flexWrap: "wrap", gap: "6px" }}>
                          {Object.entries(graphProject.signals || {})
                            .filter(([, sig]) => sig.station === Number(selectedInterface))
                            .map(([sigName, sig]) => (
                              <span
                                key={sigName}
                                className="bp-badge bp-badge--pending"
                                style={{ fontSize: "11px" }}
                              >
                                {sig.dir} · {sig.label || sigName} ({sigName} · {sig.type} · 待绑定)
                              </span>
                            ))}
                        </div>
                      )}
                      <div style={{ width: "100%", display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" }}>
                        {graphProject.stations.map((st) => (
                          <button
                            key={st.station}
                            type="button"
                            className="bp-primary"
                            onClick={() => enter(st.station)}
                          >
                            进入 {st.station}（{st.name}）查看控制步序 →
                          </button>
                        ))}
                        {Object.entries(graphProject.signals || {})
                          .filter(([, sig]) => sig.station === Number(selectedInterface))
                          .flatMap(([sigName]) =>
                            (graphProject.references?.[`IO.${sigName}`]?.uses || []).map((use, idx) => (
                              <button
                                key={`${sigName}:${use.station}:${use.step}:${idx}`}
                                type="button"
                                onClick={() => openStep(use.station, use.step)}
                              >
                                跳至 {use.station} 步 {use.step}（{sigName}）
                              </button>
                            )),
                          )}
                        <button type="button" onClick={() => setSelectedInterface(null)}>
                          关闭提示
                        </button>
                      </div>
                    </section>
                  )}

                  {(selectedOverviewStation || selectedLinkEntry) && (
                    <section className="bp-inspector" aria-label="站间对象属性检查">
                      <h3>
                        {selectedLinkEntry
                          ? `连线属性 · ${selectedLinkEntry[0]}`
                          : `工站端口 · ${selectedOverviewStation?.station} (${selectedOverviewStation?.name})`}
                      </h3>

                      {selectedOverviewStation && (
                        <div style={{ width: "100%", display: "grid", gap: "8px" }}>
                          <div style={{ fontSize: "11px" }}>
                            <strong>端口列表</strong>
                            {Object.entries(selectedOverviewStation.ports || {}).length ? (
                              <ul style={{ margin: "4px 0", paddingLeft: "18px" }}>
                                {Object.entries(selectedOverviewStation.ports || {}).map(
                                  ([portName, rawPort]) => {
                                    const port = rawPort as ExtendedStationPort;
                                    const consumers = Object.values(graphProject.links || {})
                                      .filter(
                                        (l) =>
                                          l.source ===
                                          `${selectedOverviewStation.station}.${portName}`,
                                      )
                                      .map((l) => l.target);
                                    const provider = Object.values(graphProject.links || {}).find(
                                      (l) =>
                                        l.target ===
                                        `${selectedOverviewStation.station}.${portName}`,
                                    )?.source;
                                    return (
                                      <li key={portName}>
                                        <code>{portName}</code>（{port.direction} · {port.type}
                                        {port.category ? ` · ${port.category}` : ""}）—{" "}
                                        {port.label || portName}
                                        {provider && ` · 提供者 ${provider}`}
                                        {consumers.length > 0 && ` · 使用者 ${consumers.join("、")}`}
                                        <button
                                          type="button"
                                          style={{ marginLeft: "8px", fontSize: "10px", padding: "1px 6px" }}
                                          onClick={() =>
                                            submitDeletePort(
                                              selectedOverviewStation.station,
                                              portName,
                                            )
                                          }
                                        >
                                          删除端口
                                        </button>
                                      </li>
                                    );
                                  },
                                )}
                              </ul>
                            ) : (
                              <p>暂无公开端口</p>
                            )}
                          </div>

                          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "end" }}>
                            <label>
                              新端口名
                              <input
                                value={newPortName}
                                onChange={(e) => setNewPortName(e.target.value)}
                                placeholder="例如：ReadyOut"
                              />
                            </label>
                            <label>
                              方向
                              <select
                                value={newPortDir}
                                onChange={(e) => setNewPortDir(e.target.value as "in" | "out")}
                              >
                                <option value="out">out（输出）</option>
                                <option value="in">in（输入）</option>
                              </select>
                            </label>
                            <label>
                              类型
                              <select
                                value={newPortType}
                                onChange={(e) => setNewPortType(e.target.value)}
                              >
                                <option value="Bool">Bool</option>
                                <option value="Int">Int</option>
                                <option value="Real">Real</option>
                                <option value="String">String</option>
                              </select>
                            </label>
                            <label>
                              类别
                              <select
                                value={newPortCategory}
                                onChange={(e) => setNewPortCategory(e.target.value)}
                              >
                                <option value="command">command</option>
                                <option value="feedback">feedback</option>
                                <option value="data">data</option>
                                <option value="interlock">interlock</option>
                              </select>
                            </label>
                            <label>
                              说明
                              <input
                                value={newPortLabel}
                                onChange={(e) => setNewPortLabel(e.target.value)}
                                placeholder="端口语义说明"
                              />
                            </label>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => submitAddPort(selectedOverviewStation.station)}
                            >
                              添加端口
                            </button>
                          </div>
                        </div>
                      )}

                      <div
                        style={{
                          width: "100%",
                          display: "flex",
                          flexWrap: "wrap",
                          gap: "8px",
                          alignItems: "end",
                          borderTop: "1px solid var(--bp-line)",
                          paddingTop: "8px",
                        }}
                      >
                        <label>
                          连线 ID
                          <input
                            value={editLinkId}
                            onChange={(e) => setEditLinkId(e.target.value)}
                            placeholder="Ready"
                          />
                        </label>
                        <label>
                          源端口
                          <input
                            value={editLinkSource}
                            onChange={(e) => setEditLinkSource(e.target.value)}
                            placeholder="ST01.Ready"
                          />
                        </label>
                        <label>
                          目标端口
                          <input
                            value={editLinkTarget}
                            onChange={(e) => setEditLinkTarget(e.target.value)}
                            placeholder="ST02.ReadyIn"
                          />
                        </label>
                        <label>
                          业务关系
                          <input
                            value={editLinkRelation}
                            onChange={(e) => setEditLinkRelation(e.target.value)}
                            placeholder="工件交接"
                          />
                        </label>
                        <label>
                          角色
                          <select
                            value={editLinkRole}
                            onChange={(e) =>
                              setEditLinkRole(e.target.value as StationLink["role"])
                            }
                          >
                            <option value="request">request</option>
                            <option value="ack">ack</option>
                            <option value="data">data</option>
                            <option value="interlock">interlock</option>
                          </select>
                        </label>
                        <button type="button" disabled={busy} onClick={submitSaveLink}>
                          保存连线
                        </button>
                        {editLinkId && graphProject.links?.[editLinkId] && (
                          <button
                            type="button"
                            disabled={busy}
                            style={{ color: "#8d3c2e" }}
                            onClick={() => submitDeleteLink(editLinkId)}
                          >
                            删除连线
                          </button>
                        )}
                      </div>

                      {Object.keys(graphProject.handshakes || {}).length > 0 && (
                        <div
                          style={{
                            width: "100%",
                            display: "flex",
                            flexWrap: "wrap",
                            gap: "8px",
                            alignItems: "end",
                            borderTop: "1px solid var(--bp-line)",
                            paddingTop: "8px",
                          }}
                        >
                          <label>
                            握手协议
                            <select
                              value={handshakeId}
                              onChange={(e) => {
                                const id = e.target.value;
                                setHandshakeId(id);
                                const hs = graphProject.handshakes?.[id];
                                if (hs) {
                                  setHandshakeHold(hs.request_hold);
                                  setHandshakeReset(hs.request_reset);
                                  setHandshakeAckReset(hs.ack_reset);
                                  setHandshakeNextAccept(hs.next_accept);
                                }
                              }}
                            >
                              <option value="">选择握手</option>
                              {Object.keys(graphProject.handshakes || {}).map((id) => (
                                <option key={id} value={id}>
                                  {id}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label>
                            request_hold
                            <input
                              value={handshakeHold}
                              onChange={(e) => setHandshakeHold(e.target.value)}
                            />
                          </label>
                          <label>
                            request_reset
                            <input
                              value={handshakeReset}
                              onChange={(e) => setHandshakeReset(e.target.value)}
                            />
                          </label>
                          <label>
                            ack_reset
                            <input
                              value={handshakeAckReset}
                              onChange={(e) => setHandshakeAckReset(e.target.value)}
                            />
                          </label>
                          <label>
                            next_accept
                            <input
                              value={handshakeNextAccept}
                              onChange={(e) => setHandshakeNextAccept(e.target.value)}
                            />
                          </label>
                          <button type="button" disabled={busy} onClick={submitHandshakeUpdate}>
                            确认握手保持与复位
                          </button>
                        </div>
                      )}
                    </section>
                  )}

                  <section className="bp-relations">
                    <h3>站间关系表</h3>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", marginBottom: "10px" }}>
                      <label>
                        关系名称（手工连线时使用）
                        <input
                          value={linkName}
                          onChange={(event) => setLinkName(event.target.value)}
                          placeholder="例如：工件交接"
                        />
                      </label>
                      <label>
                        查找源站、目标站或引用
                        <input
                          value={relationFilter}
                          onChange={(event) => setRelationFilter(event.target.value)}
                          placeholder="端口、工站或信号"
                        />
                      </label>
                      <label>
                        源站筛选
                        <select
                          aria-label="源站筛选"
                          value={sourceStationFilter}
                          onChange={(e) => setSourceStationFilter(e.target.value)}
                        >
                          <option value="">全部源站</option>
                          {allStationIds.map((sid) => (
                            <option key={sid} value={sid}>
                              {sid}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        目标站筛选
                        <select
                          aria-label="目标站筛选"
                          value={targetStationFilter}
                          onChange={(e) => setTargetStationFilter(e.target.value)}
                        >
                          <option value="">全部目标站</option>
                          {allStationIds.map((sid) => (
                            <option key={sid} value={sid}>
                              {sid}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>

                    <table>
                      <thead>
                        <tr>
                          <th>业务关系</th>
                          <th>请求 / 数据提供者</th>
                          <th>接收者</th>
                          <th>类型</th>
                        </tr>
                      </thead>
                      <tbody>
                        {relationEntries.map(([name, link]) => {
                          const [srcSid, srcPort] = link.source.split(".");
                          const [dstSid, dstPort] = link.target.split(".");
                          return (
                            <tr key={name}>
                              <td>
                                {link.relation} · {link.role}
                              </td>
                              <td>
                                <button
                                  type="button"
                                  onClick={() => locatePortOnOverview(srcSid, srcPort || "", name)}
                                >
                                  {link.source}
                                </button>
                              </td>
                              <td>
                                <button
                                  type="button"
                                  onClick={() => locatePortOnOverview(dstSid, dstPort || "", name)}
                                >
                                  {link.target}
                                </button>
                              </td>
                              <td>
                                <button
                                  type="button"
                                  onClick={() => locatePortOnOverview(srcSid, srcPort || "", name)}
                                >
                                  {name}
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                        {!relationEntries.length && (
                          <tr>
                            <td colSpan={4}>无匹配的站间端口关系。</td>
                          </tr>
                        )}
                      </tbody>
                    </table>

                    <h3 style={{ marginTop: "16px" }}>数据引用 · {referenceEntries.length}</h3>
                    <table>
                      <thead>
                        <tr>
                          <th>引用</th>
                          <th>提供者</th>
                          <th>使用位置（点击定位）</th>
                          <th>引用数</th>
                        </tr>
                      </thead>
                      <tbody>
                        {referenceEntries.map(([name, item]) => (
                          <tr key={name}>
                            <td>{name}</td>
                            <td>
                              <button
                                type="button"
                                onClick={() => {
                                  const [sid, port] = item.provider.split(".");
                                  if (sid && allStationIds.includes(sid)) {
                                    locatePortOnOverview(sid, port || "");
                                  } else {
                                    setNotice(`提供者：${item.provider}（使用者 ${item.uses.length} 处）`);
                                  }
                                }}
                              >
                                {item.provider}
                              </button>
                            </td>
                            <td>
                              {item.uses.map((use, index) => (
                                <button
                                  type="button"
                                  key={`${use.station}:${use.step}:${use.field}:${index}`}
                                  onClick={() => openStep(use.station, use.step)}
                                >
                                  {use.station} / {use.step} · {use.field}
                                </button>
                              ))}
                            </td>
                            <td>{item.uses.length}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </section>
                </>
              ) : (
                <section className="bp-inspector" aria-label="站内步骤与守卫编辑">
                  {currentStep ? (
                    <>
                      <h3>
                        步骤 {currentStep.step} · {currentStep.name}
                      </h3>
                      <p>
                        进入动作：{currentStep.do.map((item) => item.call || item.set).join("、") || "无"}
                      </p>
                      <p>
                        每扫条件：{currentStep.wait || "无"} · 连续 {currentStep.stable_ms || 0} ms
                      </p>
                      <p>
                        满足后：
                        {currentStep.then.map((item) => item.call || item.set).join("、") || "进入下一步"}
                      </p>
                      <p>
                        顺序出口：{currentStep.next ?? (currentStep.return ? "返回调用处" : "无")}
                      </p>
                      <label>
                        编辑字段
                        <select value={field} onChange={(event) => setField(event.target.value)}>
                          {(
                            [
                              "stable_ms",
                              "timeout_ms",
                              "name",
                              "wait",
                              "after",
                              "next",
                              "call",
                              "return",
                              "do",
                              "then",
                              "when",
                            ] as const
                          ).map((name) => (
                            <option key={name}>{name}</option>
                          ))}
                        </select>
                      </label>
                      <label>
                        新值
                        <input
                          value={fieldValue}
                          onChange={(event) => setFieldValue(event.target.value)}
                        />
                      </label>
                      <button type="button" disabled={busy} onClick={manualStep}>
                        生成手工修改提案
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        style={{ color: "#8d3c2e" }}
                        onClick={submitDeleteStep}
                      >
                        删除步骤
                      </button>
                    </>
                  ) : (
                    <p style={{ width: "100%" }}>点击画布中的步骤节点可编辑单步参数，或直接在下方插入新步骤 / 编辑站级守卫。</p>
                  )}

                  {currentStation && (
                    <>
                      <div
                        style={{
                          width: "100%",
                          display: "flex",
                          flexWrap: "wrap",
                          gap: "8px",
                          alignItems: "end",
                          borderTop: "1px solid var(--bp-line)",
                          paddingTop: "10px",
                        }}
                      >
                        <label>
                          新步号
                          <input
                            value={newStepNumber}
                            onChange={(e) => setNewStepNumber(e.target.value)}
                            placeholder="例如：15"
                          />
                        </label>
                        <label>
                          新步骤名称
                          <input
                            value={newStepName}
                            onChange={(e) => setNewStepName(e.target.value)}
                            placeholder="例如：等待上游许可"
                          />
                        </label>
                        <label>
                          插入在步号之后（可选）
                          <input
                            value={newStepAfter}
                            onChange={(e) => setNewStepAfter(e.target.value)}
                            placeholder="例如：10"
                          />
                        </label>
                        <label>
                          等待条件（可选）
                          <input
                            value={newStepWait}
                            onChange={(e) => setNewStepWait(e.target.value)}
                            placeholder="例如：Port.ReadyIn"
                          />
                        </label>
                        <button type="button" disabled={busy} onClick={submitInsertStep}>
                          插入新步骤
                        </button>
                      </div>

                      <div
                        style={{
                          width: "100%",
                          display: "flex",
                          flexDirection: "column",
                          gap: "6px",
                          borderTop: "1px solid var(--bp-line)",
                          paddingTop: "10px",
                        }}
                      >
                        <label>
                          站级守卫（guards JSON）
                          <textarea
                            rows={2}
                            value={guardsText}
                            onChange={(e) => setGuardsText(e.target.value)}
                          />
                        </label>
                        <div>
                          <button type="button" disabled={busy} onClick={submitEditGuards}>
                            更新站级守卫 (guards)
                          </button>
                        </div>
                      </div>
                    </>
                  )}
                </section>
              )}

              {showSource && (
                <section className="bp-source">
                  <h3>执行规格与源码</h3>
                  <select
                    value={sourceFile || Object.keys(proposal?.files || project.files)[0] || ""}
                    onChange={(event) => setSourceFile(event.target.value)}
                  >
                    {Object.keys(proposal?.files || project.files).map((name) => (
                      <option key={name}>{name}</option>
                    ))}
                  </select>
                  <pre>
                    {(proposal?.files || project.files)[
                      sourceFile || Object.keys(proposal?.files || project.files)[0]
                    ] || "空白工程"}
                  </pre>
                  {proposal?.preview && (
                    <details>
                      <summary>生成 SCL 与指纹</summary>
                      <code>{proposal.preview.source_sha256}</code>
                      <pre>
                        {Object.entries(proposal.preview.scl)
                          .map(([name, source]) => `${name}\n${source}`)
                          .join("\n")}
                      </pre>
                    </details>
                  )}
                </section>
              )}
            </>
          )}

          {tab === "replay" && (
            <BlueprintReplayPanel
              project={project}
              conversation={conversation}
              proposal={proposal}
              busy={busy}
              replays={replays}
              scanIndex={scanIndex}
              canReturnOrigin={Boolean(originView)}
              onScanIndexChange={setScanIndex}
              onReplaysChange={(result) => setReplays(result)}
              onLocateStep={(sid, step) => {
                setOriginView(view);
                openStep(sid, step);
                setTab("blueprint");
              }}
              onLocateProvider={(provider: ReplayProviderRef) => {
                setOriginView(view);
                const sid = provider.source.split(".")[0];
                const port = provider.source.split(".")[1] || "";
                if (allStationIds.includes(sid)) {
                  locatePortOnOverview(sid, port);
                } else {
                  setView((prev) => ({ ...prev, level: "project", station: undefined }));
                  setNotice(`${provider.endpoint} ← ${provider.source}`);
                }
                setTab("blueprint");
              }}
              onReturnOrigin={() => {
                if (originView) {
                  setView(originView);
                  setOriginView(null);
                  setTab("blueprint");
                }
              }}
              onError={(msg) => setError(msg)}
            />
          )}

          {tab === "delivery" && (
            <BlueprintDeliveryPanel
              project={project}
              proposal={proposal}
              versions={versions}
              jobs={jobs}
              busy={busy}
              onBuild={(targetHash) => run(() => build(targetHash))}
              onDownload={(job) => run(() => download(job))}
            />
          )}

          <section className="bp-composer">
            <div>
              <strong>{conversation?.title || "工程对话"}</strong>
              <span>
                项目 {project.name} · 基础版本 {short(project.spec_hash)} · 范围{" "}
                {view.level === "station"
                  ? `${view.station} / ${view.selected_step ?? "全站"}`
                  : "项目"}
              </span>
            </div>
            <textarea
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              placeholder={
                project.spec_hash
                  ? "描述要修改的步骤或站间关系"
                  : "例如：上料站发出就绪后，加工站接收任务并回执"
              }
            />
            <button
              type="button"
              className="bp-primary"
              disabled={busy || !prompt.trim()}
              onClick={submitPrompt}
            >
              生成候选提案
            </button>

            {activeCandidates.length > 0 && (
              <div className="bp-candidates" aria-label="歧义候选目标">
                <p>存在多个匹配路径或步骤，请比较行为差异后选择目标：</p>
                {activeCandidates.map((item) => (
                  <div
                    key={`${item.station}:${item.step}`}
                    style={{
                      width: "100%",
                      border: "1px solid var(--bp-line)",
                      background: "#fffefa",
                      padding: "8px 10px",
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      flexWrap: "wrap",
                      gap: "8px",
                      fontSize: "12px",
                    }}
                  >
                    <div>
                      <strong>
                        {item.call_path ? `${item.call_path} · ` : ""}
                        {item.station} · 步骤 {item.step} · {item.name}
                      </strong>
                      {item.behavior_diff && (
                        <div style={{ fontSize: "11px", color: "var(--bp-muted)" }}>
                          {item.behavior_diff}
                        </div>
                      )}
                      {item.reason && (
                        <div style={{ fontSize: "11px", color: "var(--bp-muted)" }}>
                          {item.reason}
                        </div>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: "6px" }}>
                      <button
                        type="button"
                        onClick={() => {
                          setOriginView(view);
                          openStep(item.station, item.step);
                          setTab("blueprint");
                        }}
                      >
                        定位查看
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
                        选择此目标生成提案
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {conversation?.messages.length ? (
              <details>
                <summary>对话记录 · {conversation.messages.length}</summary>
                {conversation.messages.map((message) => (
                  <p key={message.id}>
                    <b>{message.role === "user" ? "工程师" : "工作台"}</b> {message.text}
                  </p>
                ))}
              </details>
            ) : null}
          </section>
        </main>

        <aside className="bp-review">
          <h2>变更审查</h2>
          {proposal ? (
            <>
              <p>目标项目：{project.name}</p>
              <p>
                基础 {short(proposal.base_hash)} → 候选 {short(proposal.candidate_hash)}
              </p>
              <p>提案归属：{conversation?.title}</p>
              <p>
                触及工站：
                {touchedStationsList.length ? touchedStationsList.join("、") : "项目与站间关系"}
              </p>
              {proposal.preview?.external_references &&
                proposal.preview.external_references.length > 0 && (
                  <p>外部引用：{proposal.preview.external_references.join("、")}</p>
                )}
              <p>
                规格校验：{proposal.preview ? "通过" : "待验证"} · 源码{" "}
                {short(proposal.preview?.source_sha256 || "")}
              </p>

              {proposal.graph_diff && (
                <div
                  style={{
                    border: "1px solid var(--bp-line)",
                    background: "#fffefa",
                    padding: "8px",
                    fontSize: "11px",
                    marginBottom: "8px",
                  }}
                >
                  <strong>图变更摘要 (graph_diff)</strong>
                  {proposal.graph_diff.added_stations && proposal.graph_diff.added_stations.length > 0 && (
                    <p>新增工站：{proposal.graph_diff.added_stations.join("、")}</p>
                  )}
                  {proposal.graph_diff.modified_stations && proposal.graph_diff.modified_stations.length > 0 && (
                    <p>修改工站：{proposal.graph_diff.modified_stations.join("、")}</p>
                  )}
                  {proposal.graph_diff.added_steps && proposal.graph_diff.added_steps.length > 0 && (
                    <p>
                      新增步骤：
                      {proposal.graph_diff.added_steps.map((s) => `${s.station}:${s.step}`).join("、")}
                    </p>
                  )}
                  {proposal.graph_diff.modified_steps && proposal.graph_diff.modified_steps.length > 0 && (
                    <p>
                      修改步骤：
                      {proposal.graph_diff.modified_steps.map((s) => `${s.station}:${s.step}`).join("、")}
                    </p>
                  )}
                  {proposal.graph_diff.added_links && proposal.graph_diff.added_links.length > 0 && (
                    <p>新增连线：{proposal.graph_diff.added_links.join("、")}</p>
                  )}
                  {proposal.graph_diff.external_refs && proposal.graph_diff.external_refs.length > 0 && (
                    <p>外部引用：{proposal.graph_diff.external_refs.join("、")}</p>
                  )}
                </div>
              )}

              {proposal.changes && proposal.changes.length > 0 && (
                <table style={{ width: "100%", fontSize: "11px", borderCollapse: "collapse", marginBottom: "8px" }}>
                  <thead>
                    <tr>
                      <th style={{ textAlign: "left" }}>参数</th>
                      <th style={{ textAlign: "left" }}>改前</th>
                      <th style={{ textAlign: "left" }}>改后</th>
                    </tr>
                  </thead>
                  <tbody>
                    {proposal.changes.map((c, idx) => (
                      <tr key={`${c.field}:${idx}`}>
                        <td>{c.label || c.field}</td>
                        <td>{JSON.stringify(c.before)}</td>
                        <td>{JSON.stringify(c.after)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}

              {reviewDiagnostics.length > 0 && (
                <div style={{ marginBottom: "8px" }}>
                  <strong>校验诊断（{reviewDiagnostics.length}）</strong>
                  {reviewDiagnostics.map((d, idx) => (
                    <button
                      key={idx}
                      type="button"
                      style={{
                        display: "block",
                        width: "100%",
                        textAlign: "left",
                        fontSize: "11px",
                        marginTop: "4px",
                      }}
                      onClick={() => {
                        setView((prev) => focusDiagnosticView(prev, graphProject, d));
                        setTab("blueprint");
                      }}
                    >
                      [{d.severity || "error"}] {d.station || "总图"}
                      {d.step !== undefined ? ` / ${d.step}` : ""}: {d.message}
                    </button>
                  ))}
                </div>
              )}

              <details open={Boolean(project.spec_hash)}>
                <summary>规格差异</summary>
                <pre>{proposal.diff || "规格无变化"}</pre>
              </details>

              {rebasedFrom && (
                <div
                  className="bp-conflict"
                  style={{ background: "#eef5ef", borderColor: "var(--bp-green)", marginTop: "8px" }}
                >
                  <strong>重算前后差异审查</strong>
                  <p>
                    原基础 {short(rebasedFrom.base_hash)} → 新基础 {short(proposal.base_hash)}
                  </p>
                  <div style={{ display: "grid", gap: "6px" }}>
                    <details open>
                      <summary>重算前草案差异</summary>
                      <pre>{rebasedFrom.diff || "无"}</pre>
                    </details>
                    <details open>
                      <summary>重算后草案差异</summary>
                      <pre>{proposal.diff || "无"}</pre>
                    </details>
                  </div>
                  <label style={{ flexDirection: "row", alignItems: "center", gap: "6px", marginTop: "6px" }}>
                    <input
                      type="checkbox"
                      checked={rebaseReviewed}
                      onChange={(e) => setRebaseReviewed(e.target.checked)}
                    />
                    <span>我已核对重算前后差异，确认继续应用</span>
                  </label>
                </div>
              )}

              {conflict && (
                <div className="bp-conflict" style={{ marginTop: "8px" }}>
                  <strong>版本冲突</strong>
                  <p>
                    另一对话已保存 {short(conflict.current_hash)}（本草案基于{" "}
                    {short(conflict.base_hash)}）。旧草稿仍保留。
                  </p>
                  {conflictWarnings.length > 0 && (
                    <ul style={{ margin: "4px 0", paddingLeft: "18px", fontSize: "11px", color: "#8d3c2e" }}>
                      {conflictWarnings.map((w, idx) => (
                        <li key={idx}>{w}</li>
                      ))}
                    </ul>
                  )}
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "6px" }}>
                    <div>
                      <strong style={{ fontSize: "11px" }}>已保存新版本变更</strong>
                      <pre>{conflict.current_diff || "无文本差异"}</pre>
                    </div>
                    <div>
                      <strong style={{ fontSize: "11px" }}>本对话旧草案</strong>
                      <pre>{proposal.diff || "无文本差异"}</pre>
                    </div>
                  </div>
                  <button type="button" disabled={busy} onClick={() => void run(rebaseProposal)}>
                    基于新版本重算
                  </button>
                </div>
              )}

              <div className="bp-review__actions">
                <button
                  type="button"
                  onClick={() => setTab("replay")}
                >
                  比较回放
                </button>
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
            </>
          ) : (
            <p>
              选择节点、连接兼容端口或在对话中描述修改。生成候选后在这里查看差异、校验与回放。
            </p>
          )}
          <h3>工程标识</h3>
          <code>{project.project_id}</code>
          <small>视图布局独立保存，不改变执行规格、版本或源码指纹。</small>
        </aside>
      </div>
    </div>
  );
}
