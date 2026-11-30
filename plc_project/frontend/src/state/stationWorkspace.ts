import { GATEWAY_BASE, GatewayError, requestPlc } from "../lib/plcGateway";

export const STATION_API = "/api/v1/plc/af-workspace";
export type WorkspaceFiles = Record<string, string>;
export interface StepStatement { set?: string; value?: unknown; call?: string; index?: string | number; args?: unknown[]; if?: string; do?: StepStatement[] }
export interface StepHandler { if: string; do?: StepStatement[]; goto?: number; call?: string; return?: number; alarm?: { component: string; problem: string; station?: string | number; extra?: string | number } }
export interface StationStep {
  step: number; name: string; do: StepStatement[]; then: StepStatement[];
  wait?: string; stable?: string; stable_ms: number; timeout_ms?: number; after?: string;
  on_timeout?: { alarm?: { component: string; problem: string; station?: string | number; extra?: string | number }; goto?: number };
  next?: number; call?: string; return: boolean; tool_on: boolean; no_guard?: boolean; when: StepHandler[];
}
export interface Station { station: string; name: string; file: string; steps: StationStep[]; sequences: Record<string, number> }
export interface StationPort {
  id?: string;
  direction: "in" | "out";
  type: string;
  label: string;
  category?: "command" | "feedback" | "data" | "interlock";
}
export interface StationLink {
  id?: string;
  source: string;
  target: string;
  relation: string;
  role: "request" | "ack" | "data" | "interlock";
}
export interface ReferenceEntry {
  reference?: string;
  provider: string;
  uses: { station: string; step: number; field: string }[];
  count?: number;
}
export interface BlueprintNodeMeta {
  id: string;
  kind: "station" | "interface" | "host" | "imported" | "region" | "subflow";
  label?: string;
  station?: string;
  region?: string;
  restored?: boolean;
  editable?: boolean;
  reason?: string;
  ref_count?: number;
}
export interface BlueprintRelationBundle {
  id?: string;
  relation: string;
  link_ids: string[];
  links: StationLink[];
  source_stations?: string[];
  target_stations?: string[];
  expanded?: boolean;
}
export interface ImportedObjectState {
  id?: string;
  name: string;
  kind?: string;
  restored?: boolean;
  editable?: boolean;
  state?: string;
  executable?: boolean;
  station?: string;
  reason?: string;
}
export interface BlueprintDiagnostic {
  message: string;
  station?: string;
  step?: number;
  port?: string;
  link_id?: string;
}
export interface GraphDiffSummary {
  summary?: string;
  added_nodes?: string[];
  modified_nodes?: string[];
  removed_nodes?: string[];
  added_stations?: string[];
  removed_stations?: string[];
  modified_stations?: string[];
  added_steps?: { station: string; step: number; name?: string }[];
  removed_steps?: { station: string; step: number; name?: string }[];
  modified_steps?: {
    station: string;
    step: number;
    name?: string;
    changes?: { field: string; label?: string; before?: unknown; after?: unknown }[];
  }[];
  added_links?: string[];
  removed_links?: string[];
  modified_links?: string[];
  touched_stations?: string[];
  external_refs?: string[];
  validation_ok?: boolean;
  diagnostics?: BlueprintDiagnostic[];
}
export interface ClarifyCandidate {
  station: string;
  step: number;
  name: string;
  call_path?: string;
  behavior_diff?: string;
  location?: string;
  reason?: string;
}
export interface ConditionTrace {
  expression: string;
  step: number;
  expected: boolean;
  observed: boolean | null;
  missing: string[];
  providers?: { reference: string; source: string; endpoint: string }[];
}
export interface StationProject {
  name: string; title: string; profile: Record<string, string>; signal_count: number;
  signals: Record<string, { dir: string; type: string; label: string; station?: number; component?: string }>; stations: Station[];
  locations?: Record<string, string>; links?: Record<string, StationLink>;
  handshakes?: Record<string, { relation: string; request: string; ack: string; request_hold: string; request_reset: string; ack_reset: string; next_accept: string }>;
  references?: Record<string, ReferenceEntry>;
  host?: {
    owner_station?: string;
    step_station?: string;
    fault_rule?: string;
    status?: Record<string, { type?: string; value?: string; label?: string }>;
  };
}
export interface BlueprintStation extends Station {
  number: number;
  region?: string;
  initial_step?: number;
  fault_step?: number;
  ports: Record<string, StationPort>;
  guards?: StepHandler[];
}
export interface BlueprintProject extends Omit<StationProject, "stations"> { stations: BlueprintStation[] }
export interface BlueprintRecord {
  project_id: string; name: string; source: string; imported_objects: string[]; pending_relations: string[];
  object_states?: ImportedObjectState[];
  files: WorkspaceFiles; spec_hash: string; source_sha256: string; project: BlueprintProject; view: BlueprintView;
}
export interface BlueprintView {
  level?: "project" | "station"; station?: string; selected_step?: number;
  selected_station?: string; selected_port?: string; selected_link?: string;
  expanded_relations?: string[]; auto_folded_initialized?: boolean;
  viewport?: { x: number; y: number; zoom: number }; positions?: Record<string, { x: number; y: number }>;
  collapsed?: string[];
}
export interface BlueprintConversation {
  id: string; project_id: string; title: string;
  scope: string | { level?: string; station?: string; step?: number; link_id?: string };
  status?: "open" | "closed";
  drafts: string[];
  candidates?: ClarifyCandidate[];
  messages: { id: string; role: string; text: string; proposal_id?: string; ts: string; candidates?: ClarifyCandidate[] }[];
}
export interface BlueprintProposal {
  proposal_id: string; project_id: string; conversation_id: string; base_hash: string; candidate_hash: string;
  operation: Record<string, unknown>; files: WorkspaceFiles; diff: string;
  graph_diff?: GraphDiffSummary;
  state: "draft" | "applied" | "superseded" | "discarded";
  rebased_from?: {
    base_hash: string;
    current_hash: string;
    previous_diff: string;
    new_diff: string;
    collisions?: Record<string, unknown>[];
  };
  preview: StationPreview;
}
export interface CellReplay {
  spec_hash: string; project_id: string;
  trace: {
    scan: number;
    stations: Record<string, ReplayScan & { condition?: ConditionTrace; ports: Record<string, unknown> }>;
    links: Record<string, unknown>;
  }[];
  final: Record<string, { step: number; vars: Record<string, unknown> }>;
}
export interface ReplayCompareResponse {
  before: CellReplay;
  after: CellReplay;
  first_diff_scan?: number;
  first_diff_station?: string;
  scenario_name?: string;
}

export function blueprintApi<T>(projectId: string, path = "", method = "GET", body?: unknown): Promise<T> {
  return requestPlc<T>(`${STATION_API}/projects/${projectId}${path}`, body === undefined ? undefined : {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}
export interface Workspace { files: WorkspaceFiles; spec_hash: string; project: StationProject }
export interface SourceLocation { scl_file: string; scl_line: number; yaml_file: string; yaml_line: number; step?: number; field?: string }
export interface StationPreview {
  spec_hash: string; source_sha256: string; project: StationProject; manifest: { blocks: string[] }; alarms: Record<string, unknown>[];
  scl: WorkspaceFiles; signals_csv: string; source_map: { entries: SourceLocation[] };
}
export interface Proposal {
  kind: "proposal"; base_hash: string; prompt: string; files: WorkspaceFiles; station: string; step: number;
  name: string; changes: { field: string; label: string; before: unknown; after: unknown }[];
  similar_steps: { step: number; name: string }[]; diff: string; preview: StationPreview;
}
export interface Version { spec_hash: string; parent: string; label: string; created_at: string }
export interface CompileReceipt { state?: string; errorCount?: number; warningCount?: number; messages?: { state: string; path: string; line: string; description: string }[] }
export interface NativeJob {
  job_id: string; spec_hash: string; state: "running" | "done" | "failed"; created_at?: string; error?: string;
  is_historical?: boolean; version_label?: string; source_sha256?: string; io_binding?: string;
  receipt?: { ok: boolean; compile?: CompileReceipt; compile_after_reopen?: CompileReceipt;
    archive_sha256?: string; source_sha256?: string; spec_hash?: string; error?: string; io_binding?: string; runtime?: string };
}
export interface ReplayScan { step: number; name: string; state: string; alarm: string; tool_on: boolean; actions: { call: string; args: unknown[]; index?: number }[] }
export interface ReplayResult { spec_hash: string; station: string; final_step: number; vars: Record<string, unknown>; trace: ReplayScan[] }

function toDiagnostic(raw: unknown): BlueprintDiagnostic | null {
  if (!raw || typeof raw !== "object") return null;
  const item = raw as Record<string, unknown>;
  const message = typeof item.message === "string" ? item.message.trim() : "";
  if (!message) return null;
  const diag: BlueprintDiagnostic = { message };
  if (typeof item.station === "string" && item.station) diag.station = item.station;
  if (typeof item.step === "number" && Number.isFinite(item.step)) diag.step = item.step;
  if (typeof item.port === "string" && item.port) diag.port = item.port;
  if (typeof item.link_id === "string" && item.link_id) diag.link_id = item.link_id;
  return diag;
}

export function parseGatewayDetail(err: unknown): { message: string; diagnostics: BlueprintDiagnostic[] } {
  const diagnostics: BlueprintDiagnostic[] = [];
  const collectDiagnostics = (list: unknown) => {
    if (!Array.isArray(list)) return;
    for (const entry of list) {
      const parsed = toDiagnostic(entry);
      if (parsed) diagnostics.push(parsed);
    }
  };

  const rawBody = err instanceof GatewayError
    ? err.body
    : (err && typeof err === "object" && "body" in err ? (err as { body?: unknown }).body : err);

  const detail = rawBody && typeof rawBody === "object" && "detail" in rawBody
    ? (rawBody as { detail?: unknown }).detail
    : rawBody;

  let message = "";
  if (typeof detail === "string" && detail.trim()) {
    message = detail.trim();
  } else if (Array.isArray(detail)) {
    collectDiagnostics(detail);
    const firstMsg = detail
      .map(item => (item && typeof item === "object" ? String((item as { msg?: unknown; message?: unknown }).message || (item as { msg?: unknown }).msg || "") : ""))
      .find(Boolean);
    message = firstMsg || "";
  } else if (detail && typeof detail === "object") {
    const obj = detail as Record<string, unknown>;
    collectDiagnostics(obj.diagnostics);
    collectDiagnostics(obj.errors);
    if (typeof obj.message === "string" && obj.message.trim()) {
      message = obj.message.trim();
    } else if (typeof obj.detail === "string" && obj.detail.trim()) {
      message = obj.detail.trim();
    } else if (typeof obj.reason === "string" && obj.reason.trim()) {
      message = obj.reason.trim();
    } else if (diagnostics.length > 0) {
      message = diagnostics[0].message;
    }
    const singleDiag = toDiagnostic(obj);
    if (singleDiag && !diagnostics.length && (singleDiag.station || singleDiag.step !== undefined || singleDiag.port || singleDiag.link_id)) {
      diagnostics.push(singleDiag);
    }
  }

  if (!message) {
    if (err instanceof Error && err.message) message = err.message;
    else if (typeof err === "string" && err.trim()) message = err.trim();
    else message = "请求处理失败";
  }

  return { message, diagnostics };
}

export function postStation<T>(path: string, body: unknown): Promise<T> {
  return requestPlc<T>(`${STATION_API}${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
}

export function sameFiles(first: WorkspaceFiles, second: WorkspaceFiles): boolean {
  return Object.keys(first).length === Object.keys(second).length &&
    Object.keys(first).every(name => first[name] === second[name]);
}

export function firstTraceDifference(first: ReplayResult, second: ReplayResult): number {
  const length = Math.max(first.trace.length, second.trace.length);
  for (let index = 0; index < length; index += 1) {
    if (JSON.stringify(first.trace[index]) !== JSON.stringify(second.trace[index])) return index;
  }
  return -1;
}

export function kukaScans(battery: boolean): Record<string, unknown>[] {
  return Array.from({ length: 130 }, (_, index) => ({
    dt_ms: 100,
    host: { Start: index === 0, TaskNo: 7, ToolNo: 1, JobNo: 5 },
    status: {
      "Robot.CanAccept": true, "ToolId.Valid": true, "ToolId.ToolNo": 1,
      "Robot.Running": true, "Robot.ToolRun": true, "Robot.Done": index >= 75,
      "Robot.Suspended": true, "Robot.Segment": 17, "Robot.InPos": true,
      "Robot.WaitRelease": true, "Clamp.AtB": true,
      "Dock[1].Opened": true, "Dock[1].Closed": true, "Dock[1].ToolPresent": true,
      "Batt.LowPulse": battery && index === 20,
      "Batt.Remaining": 500000, "Batt.SinceLastSwap": 500000,
      "IO.BattSt_SwapDone": index >= 60 || (index >= 40 && index < 44),
    },
  }));
}

export async function downloadArchive(job: NativeJob): Promise<void> {
  const response = await fetch(`${GATEWAY_BASE}${STATION_API}/native/${job.job_id}/archive`);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(String(body?.detail || "工程归档下载失败"));
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = `工程_${job.spec_hash.slice(0, 12)}.zap19`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
