import { GATEWAY_BASE, GatewayError, requestPlc } from "../lib/plcGateway";

export const STATION_API = "/api/v1/plc/af-workspace";
export type WorkspaceFiles = Record<string, string>;
export interface StepStatement { set?: string; value?: unknown; call?: string; index?: string | number; args?: unknown[]; if?: string; do?: StepStatement[] }
export type StepAlarm = {
  component: string; problem: string; station?: string | number | null; extra?: string | number | null;
  /** Unit 对这条报警的反应（abort / stop / hold）；不写就是 abort。步骤编辑器只带着它，不改它。 */
  reaction?: string | null;
  /** 可选：显式关联物理设备键名，便于故障精确反查设备 ID 与物理位置 */
  device?: string | null;
};
export interface StepHandler { if: string; do?: StepStatement[]; goto?: number; call?: string; return?: number; alarm?: StepAlarm | null }
export interface StationStep {
  requirement?: string;
  placeholder?: boolean;
  step: number; name: string; do: StepStatement[]; then: StepStatement[];
  wait?: string; stable?: string; stable_ms: number; timeout_ms?: number; after?: string;
  on_timeout?: { alarm?: StepAlarm; goto?: number } | null;
  next?: number; call?: string; return: boolean; tool_on: boolean; no_guard?: boolean; when: StepHandler[];
}
export interface Station {
  station: string; name: string; file: string; steps: StationStep[]; sequences: Record<string, number>;
  /** process：调度节点，只经端口请求物理工位、等回执，不直接操作设备 */
  role?: "station" | "process";
  /** 这个工站所属的工位类型；有值说明它是类型的一个实例，步序和同类型的其它实例共用 */
  station_type?: string | null;
  /** 工位类型的名字（如「工具休息工位」） */
  station_type_name?: string | null;
  /** 同类型的全部实例（含自己） */
  instances?: { station: string; number: number; name: string }[];
}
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
  /** step 为 null 表示用在工站级配置里（常驻监视 guards 等），不属于某一步 */
  uses: { station: string; step: number | null; field: string }[];
  count?: number;
}
export interface FlowNodeInstance {
  id: string;
  template: string;
  version: number;
  label?: string;
  role: "hand" | "station" | "standalone";
  peer_station?: string;
  peer_node_id?: string;
  sequence?: string;
  step_range: [number, number];
  locked_steps: number[];
  profile: Record<string, string | number | boolean>;
  params: Record<string, string | number | boolean>;
  hooks: Record<string, Record<string, unknown>>;
  detached?: boolean;
}
export interface FlowTemplateCapability {
  key: string;
  label: string;
  kind: "enum" | "bool";
  default: boolean | string;
  options: { value: string; label: string }[];
  hint?: string;
}
export interface FlowTemplateParam {
  key: string;
  label: string;
  type: "int" | "bool" | "str";
  default: number | boolean | string;
  unit?: string;
  min?: number | null;
  max?: number | null;
  step?: number | null;
  hint?: string;
}
export interface FlowTemplateHook {
  key: string;
  label: string;
  step_no: number;
  description: string;
  fields: { key: string; label: string; type: string; placeholder?: string; options?: string[] }[];
}
export interface FlowTemplateSchema {
  id: string;
  version: number;
  name: string;
  short_badge: string;
  category: string;
  description: string;
  is_custom?: boolean;
  base_template_id?: string;
  keywords?: string[];
  roles: string[];
  capabilities: FlowTemplateCapability[];
  params: FlowTemplateParam[];
  hooks: FlowTemplateHook[];
  default_profile: Record<string, boolean | string>;
  default_params: Record<string, number | boolean | string>;
}
export interface FlowTemplateMatch {
  template_id: string;
  template_name: string;
  short_badge: string;
  version: number;
  confidence: number;
  matched_keywords: string[];
  suggested_mode: string;
  inferred_profile: Record<string, boolean | string>;
  reason: string;
}
export interface FlowTemplatePreview {
  template_id: string;
  template_name: string;
  short_badge: string;
  version: number;
  name: string;
  mode: string;
  profile: Record<string, boolean | string>;
  params: Record<string, number | boolean | string>;
  locked_steps: number[];
  station_io_count: number;
  hand_io_count: number;
  handshake_ports: number;
  steps: { step: number; name: string; requirement: string; locked: boolean; timeout_ms?: number | null }[];
  matched?: FlowTemplateMatch;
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
  flow_nodes?: FlowNodeInstance[];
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
  risk_level?: "SAFETY_CRITICAL" | "PROCESS_LOGIC" | "TIMING_ONLY" | string;
  requires_second_confirmation?: boolean;
  risk_reasons?: { rule: string; level: string; where?: string; message: string }[];
}
export interface ClarifyCandidate {
  station: string;
  station_name?: string;
  step: number;
  name: string;
  call_path?: string;
  wait?: string;
  actions?: string;
  timeout_ms?: number | null;
  behavior_diff?: string;
  location?: string | { station?: string; step?: number; field?: string };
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
  signals: Record<string, { dir: string; type: string; label: string; station?: number; component?: string; address?:string; tag_name?:string; source_file?:string; source_row?:number }>; stations: Station[];
  params?: Record<string, { type: string; default: string; label?: string }>;
  external_dbs?: Record<string, Record<string, unknown>>;
  locations?: Record<string, string>; links?: Record<string, StationLink>;
  handshakes?: Record<string, { relation: string; request: string; ack: string; request_hold: string; request_reset: string; ack_reset: string; next_accept: string }>;
  references?: Record<string, ReferenceEntry>;
  host?: {
    owner_station?: string;
    step_station?: string;
    fault_rule?: string;
    status?: Record<string, { type?: string; value?: string; label?: string }>;
    cmds?: Record<string, { type?: string; comment?: string; offset?: string; init?: unknown }>;
  };
}
export type ConditionTree = ["lit",string] | ["ref", string,ConditionTree|null,string|null] | ["un",string,ConditionTree] | ["bin",string,ConditionTree,ConditionTree];
export interface BlueprintStation extends Station {
  stop_step?:number|null;
  condition_trees?:Record<string,ConditionTree>;
  reserved?: boolean;
  number: number;
  region?: string;
  initial_step?: number;
  fault_step?: number;
  ports: Record<string, StationPort>;
  guards?: StepHandler[];
  tool?: { signal: string; allow?: string } | null;
  flow_nodes?: FlowNodeInstance[];
  /** 工站自己的变量（名 → 类型）和执行元件（名 → 驱动），步骤编辑器拿来当输入提示。 */
  vars?: Record<string, string>;
  devices?: Record<string, {
    io?:Record<string,string>|Record<string,string>[];
    driver: string;
    label?: string;
    count?: number | null;
    device_id?: string | string[];
    location?: string | string[];
    component?: string;
  }>;
}
export interface BlueprintProject extends Omit<StationProject, "stations"> {
  coordination?:import("../shell/Coordination").Policy;
  stations: BlueprintStation[];
  device_index?: Record<string, {
    device_id: string;
    station: string;
    station_name?: string;
    device: string;
    index?: number | null;
    driver: string;
    label: string;
    location: string;
  }>;
}
export interface LlmStatus {
  configured: boolean;
  model: string;
  base_url: string;
  env_vars?: string[];
  reason?: string;
  provider_id?: string | null;
  provider_name?: string | null;
  provider_type?: string | null;
  preset_id?: string | null;
  role_bindings?: string[] | Record<string, string>;
  has_secret?: boolean;
  masked_key?: string;
}
export interface IntakeGap {
  id: string;
  domain: "architecture" | "stations" | "devices" | "safety" | "interfaces" | string;
  question: string;
  reason?: string;
  options: { id: string; label: string; value: string }[];
}
export interface IntakeAssumption {
  id: string;
  domain: string;
  field: string;
  label: string;
  value: unknown;
  confirmed?: boolean;
  status?: "confirmed" | "rejected" | "pending" | string;
}
export interface IntakeMessage {
  role: "user" | "assistant" | string;
  content: string;
  at?: string;
  selected_options?: Record<string, string>;
}
export interface CraftDraftStation {
  id: string;
  name: string;
  count: number;
  role: string;
  devices: string[];
  exclusive_note?: string;
}
export interface CraftDraftFlowStep {
  id: string;
  label: string;
  kind: string;
  device_hint?: string;
  condition?: string;
  stable_ms?: number | null;
  timeout_ms?: number | null;
  on_fail?: "alarm" | "hold" | "retry" | "skip" | string;
}
export interface CraftDraftFlow {
  id: string;
  title: string;
  steps: CraftDraftFlowStep[];
}
export interface CraftDraftHint {
  flow_id: string;
  insert_after: number;
  message: string;
  suggested_node: CraftDraftFlowStep;
}
export interface CraftDraftInterlock {
  id: string;
  label: string;
  status: "pending" | "assumed" | "confirmed" | string;
  category: string;
}
export interface CraftDraft {
  schema?: string;
  stations: CraftDraftStation[];
  flows: CraftDraftFlow[];
  hints?: CraftDraftHint[];
  standard_nodes?: CraftDraftFlowStep[];
  interlocks: CraftDraftInterlock[];
  safety: {
    fault_reaction: "stop" | "hold" | "abort" | string;
    fault_reaction_confirmed?: boolean;
    recovery_mode: string;
    estop_readonly: boolean;
    debounce_ms: number;
    default_timeout_ms: number;
  };
  assumptions_count?: number;
  warnings: string[];
}
export interface SuggestNodesResult {
  nodes: CraftDraftFlowStep[];
  source: string;
  notice: string;
}
export interface CodesysExportResult {
  manifest: {
    brand: string;
    target: string;
    delivery_level: string;
    ide_compiled: boolean;
    import_hint: string;
    duts: string[];
    gvls: string[];
    pous: string[];
    ir_hash?: string;
    sys_time_dependency?: {
      uses_sys_time: boolean;
      callers: string[];
      severity?: "warning" | "info" | string;
    };
    warnings?: string[];
    verification?: {
      tc6_deep?: { passed: boolean; errors?: string[] };
      full_st_static?: {
        checked: boolean;
        passed: boolean;
        scope?: string;
        engine?: string;
        external_compiler?: { name: string; path: string } | null;
        files_checked?: number;
        error_count?: number;
        errors?: string[];
      };
      ironplc?: {
        checked: boolean;
        passed: boolean;
        version?: string;
        scope?: string;
        scope_detail?: string;
        reason?: string;
      };
    };
  };
  lint_report: {
    passed: boolean;
    violations: { rule: string; where: string; message: string }[];
  };
  alarm_count: number;
  file_count: number;
  files: string[];
}
export interface IntakeSession {
  session_id: string;
  project_id: string;
  turn_count: number;
  messages: IntakeMessage[];
  spec: Record<string, unknown>;
  domain_status: Record<string, "complete" | "incomplete" | "assumed" | string>;
  blocking_gaps: IntakeGap[];
  assumptions: IntakeAssumption[];
  ready_to_generate: boolean;
  completeness_pct: number;
  interview_mode?: "guided" | "redescribe" | string;
  turn_budget?: number;
  remaining_turns?: number;
  warnings?: string[];
  craft_draft?: CraftDraft;
  preview_analysis?: BlueprintAnalysis | null;
  combined_prompt?: string;
  updated_at?: string;
}
export interface IntakeTurnResult {
  status: "ok" | "ready" | "refining" | "llm_required" | "llm_error";
  engine?: string;
  message?: string;
  assistant_reply?: string;
  session: IntakeSession;
  preview_analysis?: BlueprintAnalysis | null;
  llm_status: LlmStatus;
}
export interface ConfirmPlanPayload {
  kind: "confirm_plan";
  plan_id: string;
  base_hash?: string;
  prompt?: string;
  understood_summary: string;
  operations: Record<string, unknown>[];
  impact_level?: "high" | "low" | string;
  impact_reasons?: string[];
  affected_stations?: string[];
  message: string;
  llm_status?: LlmStatus;
}
export interface ClarifyPayload {
  review?: {
    rule: string;
    base_hash: string;
    station: string;
    step: number | null;
    findings: { title: string; detail: string }[];
    scope: "" | "position" | "tool";
  };
  kind: "clarify";
  message: string;
  understood_summary?: string;
  questions?: string[];
  ambiguities?: { text?: string; reason?: string }[];
  missing_slots?: string[];
  unmapped_clauses?: string[];
  candidates?: ClarifyCandidate[];
  unresolved?: unknown[];
  llm_status?: LlmStatus;
}
export interface BlueprintRecord {
  release_blockers?: string[];
  project_id: string; name: string; source: string; imported_objects: string[]; pending_relations: string[];
  object_states?: ImportedObjectState[];
  files: WorkspaceFiles; spec_hash: string; source_sha256: string; project: BlueprintProject; view: BlueprintView;
  scl?: WorkspaceFiles;
  af_manifest?: Record<string, unknown>;
  llm_status?: LlmStatus;
  assumptions?: IntakeAssumption[];
}
export interface BlueprintView {
  level?: "project" | "station"; station?: string; selected_step?: number;
  projectViewMode?: "workflow" | "wiring" | "process" | "logic" | "timing";
  stationLogicMode?: "sfc" | "canvas";
  analysisMode?:"process"|"logic"|"timing"|"wiring";
  selected_station?: string; selected_port?: string; selected_link?: string;
  expanded_relations?: string[]; auto_folded_initialized?: boolean;
  viewport?: { x: number; y: number; zoom: number }; positions?: Record<string, { x: number; y: number }>;
  collapsed?: string[];
}
export interface BlueprintConversation {
  capacity_review?: ClarifyPayload;
  id: string; project_id: string; title: string;
  scope: string | { level?: string; station?: string; step?: number; link_id?: string };
  status?: "open" | "closed";
  drafts: string[];
  pending_draft_id?: string | null;
  pending_draft_stale?: boolean;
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
    dt_ms?:number;
    coordination?:import("../shell/Coordination").ControlState;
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
  const init: RequestInit = { method };
  if (body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  return requestPlc<T>(`${STATION_API}/projects/${encodeURIComponent(projectId)}${path}`, init);
}
export interface SourceLocation { scl_file: string; scl_line: number; yaml_file: string; yaml_line: number; step?: number; field?: string }
export interface StationPreview {
  spec_hash: string; source_sha256: string; project: StationProject; manifest: { blocks: string[] }; alarms: Record<string, unknown>[];
  scl: WorkspaceFiles; signals_csv: string; source_map: { entries: SourceLocation[] };
}
export interface Version { spec_hash: string; parent: string; label: string; created_at: string }
export interface CompileReceipt { state?: string; errorCount?: number; warningCount?: number; messages?: { state: string; path: string; line: string; description: string }[] }
export interface NativeJob {
  monitor_map_sha256?: string;
  job_id: string; spec_hash: string; state: "running" | "done" | "failed"; created_at?: string; error?: string;
  is_historical?: boolean; version_label?: string; source_sha256?: string; io_binding?: string;
  receipt?: { ok: boolean; compile?: CompileReceipt; compile_after_reopen?: CompileReceipt;
    archive_sha256?: string; source_sha256?: string; spec_hash?: string; error?: string; io_binding?: string; runtime?: string };
}
/** 回放/在线监控共用的“一个工站一个扫描周期”的状态。blocked 只在在线快照里有（网关按“步在跑、等待条件为假”算出）。 */
export interface ReplayScan { capture?: import("../shell/CaptureQuality").Capture; step: number; name: string; state: string; alarm: string; tool_on: boolean; actions: { call: string; args: unknown[]; index?: number }[]; blocked?: boolean; observations?: Record<string,unknown>; evaluated_step?:number }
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

/** 回放预置场景：KUKA 工具单元 130 个扫描周期；battery 为真时第 20 周期出现一次电池低脉冲。 */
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

// ---------------------------------------------------------------------------
// P2 / P3: Engineering Documents, Provenance Facts, IO Binding & NL Synthesizer
// ---------------------------------------------------------------------------

export type DocKind = "auto" | "io_excel" | "tia_pdf" | "host_comm" | "db_scl";

export interface ProjectDocument {
  doc_id: string;
  filename: string;
  doc_kind: string;
  size_bytes: number;
  sha256: string;
  uploaded_at: string;
  stats: {
    io_count: number;
    /** IO 表里没有被采用的非 IO 变量数（%M 中间变量等）；这个字段之前的资料没有。 */
    non_io_count?: number;
    db_count: number;
    host_comm_count: number;
    collision_count?: number;
  };
  /** 解析时的提醒，不阻断上传（例如像物理 IO 但写法不合法的地址）。 */
  warnings?: string[];
}

/** 资料解析结果的一句话摘要：只说真实提取到的东西；没被采用的非 IO 变量单独报数。 */
export function documentParseSummary(stats: ProjectDocument["stats"]): string {
  const parts = [`IO 变量 ${stats.io_count} 个`];
  const nonIo = stats.non_io_count ?? 0;
  if (nonIo > 0) parts.push(`非 IO 变量 ${nonIo} 个（未采用）`);
  if (stats.host_comm_count > 0) parts.push(`上位机字段 ${stats.host_comm_count} 个`);
  if (stats.db_count > 0) parts.push(`DB 契约 ${stats.db_count} 个`);
  return parts.join("，");
}

export interface IoEntry {
  id: string;
  name: string;
  data_type: string;
  logical_address: string;
  dir: "I" | "Q";
  byte: number;
  bit: number | null;
  width: string;
  comment: string;
  station_hint?: string;
  source_file: string;
  source_sheet?: string;
  source_row?: number;
  doc_kind?: string;
}

export interface HostCommItem {
  id?: string;
  db_name?: string;
  section?: string;
  direction: "param" | "status" | "cmd" | string;
  field_name: string;
  data_type: string;
  offset?: string | number;
  bit_length?: number;
  comment?: string;
  label?: string;
  default?: string;
  value?: string;
  owner_station?: string;
  source_file?: string;
  source_row?: number;
}

export interface DocumentListPayload {
  documents: ProjectDocument[];
  facts: {
    io_entries: IoEntry[];
    db_blocks: Record<string, unknown>[];
    host_comm: HostCommItem[];
    collisions: Record<string, unknown>[];
  };
}

export interface IoSuggestion {
  entry_id: string;
  address: string;
  tag_name: string;
  score: number;
  confidence: "high" | "medium" | "low";
  reason: string;
  source_file: string;
  source_row?: number;
  /** rule 是规则按符号名/关键词对上的，llm 是 AI 语义推荐。 */
  source?: "rule" | "llm";
}

/** 一条绑定是自动绑上去的依据：按符号名对上的，还是 AI 语义匹配的。 */
export interface IoAutoBinding {
  address: string;
  method: "ai" | "rule";
  score?: number;
  reason?: string;
}

export interface IoBindingRow {
  signal: string;
  dir: "I" | "Q";
  type: string;
  station: string;
  component: string;
  label: string;
  address: string;
  tag_name: string;
  source_file: string;
  source_row?: number | null;
  status: "bound" | "suggested" | "unbound" | "conflict";
  suggestion?: IoSuggestion | null;
  /** 地址还是自动绑定时的那一个才有值；人工改绑之后为 null。 */
  auto_binding?: IoAutoBinding | null;
}

export interface IoAutoBindingResult {
  applied: (IoAutoBinding & { signal: string; tag_name: string })[];
  skipped: "" | "no_spec" | "no_match";
  spec_hash: string;
  io_binding?: Record<string, unknown> | null;
  binding_view?: IoBindingView | null;
  error?: string;
}

export interface IoBindingView {
  summary: {
    total: number;
    bound: number;
    pending: number;
    suggested_high: number;
    conflicts: number;
  };
  rows: IoBindingRow[];
  available_entries: IoEntry[];
  host_comm: HostCommItem[];
  db_blocks: Record<string, unknown>[];
  collisions: Record<string, unknown>[];
}

export interface IoPickGroups {
  /** 还没被任何信号绑定的点位，排在下拉的前面。 */
  free: IoEntry[];
  /** 已经绑给别的信号的点位，排在最后；owner 是现在占用它的信号。 */
  taken: { entry: IoEntry; owner: string }[];
}

/**
 * 手工选地址时候选的顺序：没绑过的在前，已经绑了的在底部。
 * 本信号自己当前绑的地址不算“被别人占用”，仍然排在前面，免得一打开下拉就跳走。
 */
export function orderEntriesForPicking(
  entries: IoEntry[],
  rows: Pick<IoBindingRow, "signal" | "address">[],
  signal: string,
): IoPickGroups {
  const owners = new Map<string, string[]>();
  for (const row of rows) {
    const address = row.address.trim().toUpperCase();
    if (!address || row.signal === signal) continue;
    owners.set(address, [...(owners.get(address) ?? []), row.signal]);
  }
  const free: IoEntry[] = [];
  const taken: { entry: IoEntry; owner: string }[] = [];
  for (const entry of entries) {
    const owner = owners.get(entry.logical_address.trim().toUpperCase());
    if (owner) taken.push({ entry, owner: owner.join("、") });
    else free.push(entry);
  }
  return { free, taken };
}

/** 自动绑定结果的一句话摘要：只说真实发生的事，没绑上新点位时返回空串。 */
export function describeAutoBinding(result: IoAutoBindingResult | null | undefined): string {
  if (!result) return "";
  if (result.error) return `自动绑定没有完成：${result.error}`;
  if (!result.applied?.length) return "";
  const ai = result.applied.filter((item) => item.method === "ai").length;
  const rule = result.applied.length - ai;
  const parts: string[] = [];
  if (rule) parts.push(`符号名匹配 ${rule} 个`);
  if (ai) parts.push(`AI 语义 ${ai} 个`);
  return `已自动绑定 ${result.applied.length} 个（${parts.join("、")}）`;
}

export interface BlueprintClarificationOption {
  id: string;
  label: string;
  description?: string;
}

export interface BlueprintClarification {
  id: string;
  question: string;
  default?: string;
  options: BlueprintClarificationOption[];
}

export interface BlueprintAnalysis {
  coordination?:import("../shell/Coordination").Policy;
  routes?: {key: number | null; calls: {station: string; title: string}[]}[];
  selector?: string;
  status: string;
  message?: string;
  llm_status?: LlmStatus;
  source: "llm" | "deterministic";
  project_summary: string;
  af_version: string;
  /** process：调度节点 + 物理工位（工位类型与实例）；line：相邻工位直接握手 */
  structure?: "process" | "line";
  process?: { id?: string; name?: string; number?: number } | null;
  /** 调度节点依次发出的请求 */
  calls?: { station: string; service: string; title?: string }[];
  stations: {
    id: string;
    number: number;
    name: string;
    unit: string;
    /** 调度结构下由编译器按顺序分配，这里为空 */
    em_index: number | null;
    shared?: boolean;
    stop_step?: number | null;
    fault_step?: number;
    /** 这个工位类型的实例 */
    instances?: { id: string; number: number; name: string }[];
    /** 物理工位对调度节点暴露的服务（动作 + 完成回执） */
    services?: { key: string; device: string; name: string; title: string; phase: string }[];
    devices: { id: string; driver: string; label: string; io_pins: Record<string, string> }[];
  }[];
  device_preview?: {
    device_id: string;
    station: string;
    station_name: string;
    device: string;
    driver: string;
    label: string;
    location: string;
  }[];
  handshakes: Record<string, unknown>[];
  safety: { inputs?: Record<string, string>; outputs?: Record<string, string>; reaction: string; stop_step?: number | null };
  allocations?: Record<string, string[]>;
  host_params: Record<string, unknown>;
  host_status: Record<string, unknown>;
  matched_io_preview: {
    signal: string;
    dir: "I" | "Q";
    label: string;
    address: string;
    tag_name: string;
    source_file: string;
    score: number;
  }[];
  clarifications: BlueprintClarification[];
  plan: Record<string, unknown>;
}

export interface BlueprintGenerateResult {
  spec_hash: string;
  manifest: Record<string, unknown>;
  scl: Record<string, string>;
  project: BlueprintProject;
  object_states?: ImportedObjectState[] | Record<string, unknown>;
  io_binding?: Record<string, unknown>;
  binding_view?: IoBindingView;
  analysis?: BlueprintAnalysis;
  assumptions?: IntakeAssumption[];
  repair_rounds: number;
  repair_log: string[];
  fallback_used?: string | null;
  auto_bound_io: Record<string, unknown>[];
  /** 生成后 AI 语义补绑的那一轮；生成时没开自动绑定则没有。 */
  auto_binding?: IoAutoBindingResult | null;
  compiled_summary?: {
    af_version: string;
    stations: string[];
    ob_plan: { number?: number | string; name?: string; layer?: string }[];
    lint_violations: number;
  };
}

function validDocument(doc: ProjectDocument | undefined): boolean {
  return !!doc && typeof doc.doc_id === "string" && !!doc.doc_id && typeof doc.filename === "string"
    && typeof doc.stats?.io_count === "number" && typeof doc.stats?.db_count === "number"
    && typeof doc.stats?.host_comm_count === "number"
    && (doc.warnings == null || (Array.isArray(doc.warnings) && doc.warnings.every(w => typeof w === "string")));
}

function checkedList<T extends DocumentListPayload>(data: T): T {
  if (!Array.isArray(data?.documents) || !data.documents.every(validDocument) || !data.facts) {
    throw new Error("资料清单不完整，请重新打开项目核对。");
  }
  return data;
}

export async function listDocuments(projectId: string): Promise<DocumentListPayload> {
  return checkedList(await requestPlc<DocumentListPayload>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/documents`));
}

// Upload returns one file's metadata and aggregate facts, unlike list and delete.
interface UploadReceipt {
  document: ProjectDocument;
  facts: DocumentListPayload["facts"];
  auto_binding?: IoAutoBindingResult;
}

export async function uploadDocument(
  projectId: string,
  file: File,
  docKind: DocKind = "auto",
): Promise<UploadReceipt> {
  const form = new FormData();
  form.append("file", file);
  form.append("doc_kind", docKind);
  const receipt = await requestPlc<UploadReceipt>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/documents/upload`, {
    method: "POST",
    body: form,
  });
  if (!validDocument(receipt?.document) || !receipt.facts) {
    throw new Error("上传回执不完整。请重新打开项目核对资料，避免重复上传。");
  }
  return receipt;
}

export async function deleteDocument(
  projectId: string,
  docId: string,
): Promise<{ deleted: string; documents: ProjectDocument[]; facts: DocumentListPayload["facts"] }> {
  return checkedList(await requestPlc<DocumentListPayload & {deleted: string}>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/documents/${encodeURIComponent(docId)}`, { method: "DELETE" },
  ));
}

export function getIoBindings(projectId: string, useLlm = false): Promise<IoBindingView> {
  return requestPlc<IoBindingView>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/io-bindings?use_llm=${useLlm ? "true" : "false"}`);
}

export function applyIoBindings(
  projectId: string,
  bindings: { signal: string; address: string; tag_name?: string }[],
  allowManual = false,
  label = "应用实体 IO 绑定",
): Promise<{ spec_hash: string; manifest: Record<string, unknown>; scl: Record<string, string>; io_binding: Record<string, unknown>; binding_view: IoBindingView }> {
  return requestPlc(`${STATION_API}/projects/${encodeURIComponent(projectId)}/io-bindings/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ bindings, allow_manual: allowManual, label }),
  });
}

export function applyHostComm(
  projectId: string,
  items: HostCommItem[],
  label = "同步上位机通信表",
): Promise<{ spec_hash: string; manifest: Record<string, unknown>; scl: Record<string, string>; project: BlueprintProject }> {
  return requestPlc(`${STATION_API}/projects/${encodeURIComponent(projectId)}/host-comm/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items, label }),
  });
}

/**
 * 再跑一轮自动绑定：只绑拿得准的（符号名一致、AI 语义匹配，一对一且方向/类型兼容），
 * 已经绑过的不动。蓝图改过、新加了信号之后用它补绑。
 */
export function autoBindIo(projectId: string, useLlm = true, label = "自动 IO 绑定"): Promise<IoAutoBindingResult> {
  return requestPlc<IoAutoBindingResult>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/io-bindings/auto`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ use_llm: useLlm, label }),
  });
}

export function fetchLlmStatus(): Promise<LlmStatus> {
  return requestPlc<LlmStatus>(`${STATION_API}/llm/status`);
}

export function getIntakeSession(
  projectId: string,
): Promise<{ session: IntakeSession; llm_status: LlmStatus }> {
  return requestPlc<{ session: IntakeSession; llm_status: LlmStatus }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/intake`,
  );
}

export function postIntakeTurn(
  projectId: string,
  message: string,
  selectedOptions: Record<string, string> = {},
  useLlm = true,
  requireLlm = false,
): Promise<IntakeTurnResult> {
  return requestPlc<IntakeTurnResult>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/intake/turn`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message,
      selected_options: selectedOptions,
      use_llm: useLlm,
      require_llm: requireLlm,
    }),
  });
}

export function resetIntakeSession(
  projectId: string,
): Promise<{ session: IntakeSession; llm_status: LlmStatus }> {
  return requestPlc<{ session: IntakeSession; llm_status: LlmStatus }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/intake`,
    { method: "DELETE" },
  );
}

export function patchIntakeDraft(
  projectId: string,
  patch: Record<string, unknown>,
): Promise<{ session: IntakeSession; craft_draft: CraftDraft }> {
  return requestPlc<{ session: IntakeSession; craft_draft: CraftDraft }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/intake/draft`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    },
  );
}

export function suggestIntakeNodes(
  projectId: string,
  instruction: string,
  prevLabel = "",
  nextLabel = "",
): Promise<SuggestNodesResult> {
  return requestPlc<SuggestNodesResult>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/intake/suggest-nodes`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction, prev_label: prevLabel, next_label: nextLabel }),
    },
  );
}

export function commitCraftDraft(
  projectId: string,
  safety?: {
    confirm_safety?: boolean;
    safety_ack_reason?: string;
    confirmed_by?: string;
  },
): Promise<{ spec_hash: string; manifest: Record<string, unknown>; project: Record<string, unknown> }> {
  const init: RequestInit = { method: "POST" };
  if (safety) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(safety);
  }
  return requestPlc(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/intake/commit-draft`,
    init,
  );
}

export function exportCodesysL1(projectId: string): Promise<CodesysExportResult> {
  return requestPlc<CodesysExportResult>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/export/codesys`, {
    method: "POST",
  });
}

export function codesysDownloadUrl(projectId: string): string {
  return `${GATEWAY_BASE}${STATION_API}/projects/${encodeURIComponent(projectId)}/export/codesys/download`;
}

export interface HardwareController {
  model_id: string;
  vendor: string;
  display_name: string;
  target_family: "siemens" | "codesys" | "inovance" | "twincat3" | string;
  delivery_level: "L1" | "L2" | string;
  fieldbus: string;
  address_syntax: string;
  max_di: number;
  max_do: number;
  max_ai?: number;
  max_ao?: number;
  max_axes: number;
  work_memory_kb?: number;
  min_cycle_ms: number;
  supports_safety_f_cpu: boolean;
  order_number: string;
}

export interface HardwareFitFinding {
  code: string;
  severity: "error" | "warn" | "info" | string;
  message: string;
}

export interface HardwareFitReport {
  passed: boolean;
  target_family: string;
  delivery_level: string;
  usage: {
    di: number;
    max_di: number;
    do: number;
    max_do: number;
    ai?: number;
    max_ai?: number;
    ao?: number;
    max_ao?: number;
    axes: number;
    max_axes: number;
    unbound: number;
  };
  findings: HardwareFitFinding[];
}

export interface HardwareSafetyChannel {
  logical_signal: string;
  channel_type: string;
  physical_address: string;
  safety_module?: string;
}

export interface HardwareBindingSpec {
  schema?: string;
  binding_id: string;
  display_name?: string;
  target: "siemens" | "codesys" | "inovance" | "twincat3" | string;
  controller_model_id: string;
  profile?: Record<string, string>;
  io_bindings?: Record<string, { address?: string; tag_name?: string }>;
  safety_channels?: HardwareSafetyChannel[];
  opcua?: Record<string, unknown>;
}

export interface HardwareBindingSavePayload {
  target: string;
  display_name?: string;
  controller_model_id?: string;
  profile?: Record<string, string>;
  io_bindings?: Record<string, { address?: string; tag_name?: string }>;
  safety_channels?: HardwareSafetyChannel[];
  opcua?: Record<string, unknown>;
}

export function listBindings(projectId: string): Promise<{ bindings: HardwareBindingSpec[] }> {
  return requestPlc<{ bindings: HardwareBindingSpec[] }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/bindings`,
  );
}

export function saveBinding(
  projectId: string,
  bindingId: string,
  payload: HardwareBindingSavePayload,
): Promise<{ binding: HardwareBindingSpec; fit: HardwareFitReport | null }> {
  return requestPlc<{ binding: HardwareBindingSpec; fit: HardwareFitReport | null }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/bindings/${encodeURIComponent(bindingId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
}

export function deleteBinding(
  projectId: string,
  bindingId: string,
): Promise<{ deleted: string }> {
  return requestPlc<{ deleted: string }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/bindings/${encodeURIComponent(bindingId)}`,
    { method: "DELETE" },
  );
}

export function exportForBinding(
  projectId: string,
  bindingId: string,
): Promise<Record<string, unknown>> {
  return requestPlc<Record<string, unknown>>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/export?binding_id=${encodeURIComponent(bindingId)}`,
    { method: "POST" },
  );
}

export function bindingExportDownloadUrl(projectId: string, bindingId: string): string {
  return `${GATEWAY_BASE}${STATION_API}/projects/${encodeURIComponent(projectId)}/export/download?binding_id=${encodeURIComponent(bindingId)}`;
}

export function ackAssumptions(
  projectId: string,
  ids: string[] = [],
  options?: {
    status?: "confirmed" | "rejected";
    value?: unknown;
    updates?: Record<string, unknown>;
  },
): Promise<{ assumptions: IntakeAssumption[] }> {
  const body: Record<string, unknown> = { ids };
  if (options?.status) body.status = options.status;
  if (options && "value" in options && options.value !== undefined) body.value = options.value;
  if (options?.updates) body.updates = options.updates;
  return requestPlc<{ assumptions: IntakeAssumption[] }>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/assumptions/ack`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function analyzeBlueprint(
  projectId: string,
  prompt: string,
  answers: Record<string, string> = {},
  useLlm = true,
  requireLlm = false,
): Promise<BlueprintAnalysis> {
  return requestPlc<BlueprintAnalysis>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/analyze`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt, answers, use_llm: useLlm, require_llm: requireLlm }),
  });
}

export function generateBlueprint(
  projectId: string,
  payload: {
    prompt: string;
    answers?: Record<string, string>;
    plan?: Record<string, unknown> | null;
    auto_bind_io?: boolean;
    auto_apply_flow_templates?: boolean;
    use_llm?: boolean;
    require_llm?: boolean;
    assumptions?: IntakeAssumption[];
    label?: string;
    confirm_safety?: boolean;
    safety_ack_reason?: string;
    confirmed_by?: string;
  },
): Promise<BlueprintGenerateResult> {
  return requestPlc<BlueprintGenerateResult>(`${STATION_API}/projects/${encodeURIComponent(projectId)}/blueprint/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      auto_bind_io: true,
      use_llm: true,
      label: "自然语言生成蓝图",
      ...payload,
    }),
  });
}

export function fetchFlowTemplates(
  options?: { includeSubflows?: boolean },
): Promise<{ templates: FlowTemplateSchema[] }> {
  const qs = options?.includeSubflows ? "?include_subflows=true" : "";
  return requestPlc<{ templates: FlowTemplateSchema[] }>(`${STATION_API}/flow-templates${qs}`);
}

export function createCustomFlowTemplate(
  payload: Record<string, unknown>,
): Promise<{ template: FlowTemplateSchema }> {
  return requestPlc<{ template: FlowTemplateSchema }>(`${STATION_API}/flow-templates/custom`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function updateCustomFlowTemplate(
  templateId: string,
  payload: Record<string, unknown>,
): Promise<{ template: FlowTemplateSchema }> {
  return requestPlc<{ template: FlowTemplateSchema }>(
    `${STATION_API}/flow-templates/custom/${encodeURIComponent(templateId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
}

export function deleteCustomFlowTemplate(
  templateId: string,
): Promise<{ deleted: string }> {
  return requestPlc<{ deleted: string }>(
    `${STATION_API}/flow-templates/custom/${encodeURIComponent(templateId)}`,
    { method: "DELETE" },
  );
}

export const deleteCustomTemplate = deleteCustomFlowTemplate;

export interface TrashedProjectItem {
  id: string;
  project_id?: string;
  name: string;
  source?: string;
  spec_hash?: string;
  deleted_at?: string;
  updated_at?: number;
  trash_id?: string;
}

export function listTrashedProjects(): Promise<{ projects: TrashedProjectItem[] }> {
  return requestPlc<{ projects: TrashedProjectItem[] }>(`${STATION_API}/projects/trash`);
}

export function restoreProject(
  projectId: string,
): Promise<{ restored: boolean; project: BlueprintRecord | null }> {
  return requestPlc<{ restored: boolean; project: BlueprintRecord | null }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/restore`,
    { method: "POST" },
  );
}

export function convertImportedObject(
  projectId: string,
  blockName: string,
  payload?: { station_id?: string; label?: string },
): Promise<Record<string, unknown> & { project?: BlueprintRecord; spec_hash?: string; station?: string }> {
  return requestPlc(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/imported-objects/${encodeURIComponent(blockName)}/convert-station`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    },
  );
}

export function bindDbBlocks(
  projectId: string,
  blocks?: string[] | Record<string, unknown>[],
  label = "绑定外部 DB 契约",
): Promise<{ spec_hash?: string; external_dbs?: Record<string, unknown>; project?: BlueprintProject }> {
  const dbBlocksPayload = Array.isArray(blocks)
    ? blocks.map((item) => (typeof item === "string" ? { name: item } : item))
    : undefined;
  const blockNames = Array.isArray(blocks)
    ? blocks
        .map((item) => (typeof item === "string" ? item : String((item as { name?: string }).name || "")))
        .filter(Boolean)
    : undefined;
  return requestPlc(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/db-blocks/bind`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...(dbBlocksPayload !== undefined ? { db_blocks: dbBlocksPayload } : {}),
        ...(blockNames ? { block_names: blockNames } : {}),
        label,
      }),
    },
  );
}

export function archiveProjectMethod(
  projectId: string,
  methodId: string,
): Promise<{ archived?: string; method_id?: string; deleted?: string }> {
  return requestPlc(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/methods/${encodeURIComponent(methodId)}`,
    { method: "DELETE" },
  );
}

export interface TargetProbeTarget {
  kind: "predicate" | "handshake" | string;
  label?: string;
  station?: string;
  step?: number;
  expression?: string;
  pair?: string[];
  runnable?: boolean;
}

export interface TargetProbeStatus {
  available: boolean;
  ironplc_available?: boolean;
  version?: string;
  reason?: string;
  probe_targets: TargetProbeTarget[];
}

export function fetchTargetProbeStatus(projectId: string): Promise<TargetProbeStatus> {
  return requestPlc<TargetProbeStatus>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/targets/probe/status`,
  );
}

export function saveStationAsTemplate(
  projectId: string,
  stationId: string,
  payload: Record<string, unknown>,
): Promise<{ template: FlowTemplateSchema }> {
  return requestPlc<{ template: FlowTemplateSchema }>(
    `${STATION_API}/projects/${encodeURIComponent(projectId)}/stations/${encodeURIComponent(stationId)}/save-as-template`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
}

export function matchFlowTemplates(
  name: string,
  prompt = "",
): Promise<{ query: string; matches: FlowTemplateMatch[]; top_match: FlowTemplateMatch | null }> {
  return requestPlc(`${STATION_API}/flow-templates/match`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, prompt }),
  });
}

export function previewFlowTemplate(
  payload: Record<string, unknown>,
): Promise<FlowTemplatePreview> {
  return requestPlc<FlowTemplatePreview>(`${STATION_API}/flow-templates/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}
