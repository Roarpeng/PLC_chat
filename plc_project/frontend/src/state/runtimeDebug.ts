/**
 * 调试闭环的前端状态层：仿真器、下载、OPC UA 监控会话，以及“实时快照 → 蓝图画布扫描态”的转换。
 *
 * 这里是仓库里唯一出现 `/api/v1/plc/af-runtime` 路径的模块，和 stationWorkspace.ts 之于
 * af-workspace 的关系一样。两条产品约束落在类型上：
 *   - 下载只能由人触发：`downloadToPlc` 的请求体类型要求 `confirm: true`，界面用二次确认框收集；
 *   - 监控只读：这里没有任何写变量、强制变量的接口。
 */
import { GatewayError, requestPlc } from "../lib/plcGateway";
import type { BlueprintProject, CellReplay, ConditionTrace, StationLink } from "./stationWorkspace";

export const RUNTIME_API = "/api/v1/plc/af-runtime";

// ---------------------------------------------------------------- 网关数据形态

export interface RuntimeErrorInfo {
  code?: string;
  message?: string;
  innerMessages?: string[];
  compilerErrors?: string[];
  retryable?: boolean;
}

export interface PlcSimInstance {
  name: string;
  state: string;
  ips: string[];
  article?: string | null;
  communicationInterface?: string | null;
  mappingCheck?: string | null;
  mappedAdapter?: string | null;
  ownedByThisProcess?: boolean;
  detail?: Record<string, unknown> | null;
}

export interface PlcSimNetInterface {
  index: number;
  name: string;
  description: string;
  ipv4?: string | null;
  prefixLength?: number | null;
  suggestedInstanceIp?: string | null;
  suggestedMask?: string | null;
}

export interface PlcSimStatus {
  ok: boolean;
  apiPath?: string;
  version?: string | null;
  available?: boolean;
  networkMode?: string | null;
  heldInstance?: PlcSimInstance | null;
  registeredInstances?: PlcSimInstance[];
  netInterfaces?: PlcSimNetInterface[];
  defaultAdapter?: string | null;
  /** 已识别的环境问题与修复办法（需要管理员时网关会明确写出）。 */
  notes?: string[];
  error?: RuntimeErrorInfo;
}

export type PlcSimAction = "run" | "stop" | "memoryReset" | "powerOff" | "unregister" | "ipSuite";

export interface PlcSimOperation {
  ok: boolean;
  action: string;
  code?: string;
  message?: string;
  requestedName?: string;
  reused?: boolean;
  networkMode?: string;
  adapter?: string;
  instance?: PlcSimInstance | null;
  environmentNotes?: string[];
  elapsedSeconds?: number;
}

export interface PlcSimReadResult {
  ok: boolean;
  tag: string;
  value?: unknown;
  dataType?: string;
  raw?: Record<string, unknown> | null;
  code?: string;
  message?: string;
}

export interface BridgeSessionHealth {
  ok?: boolean;
  status?: string;
  version?: string;
  openProject?: string;
  plcSimInstance?: string | null;
  hardwareDirty?: boolean;
  busy?: boolean;
}

export interface RuntimeBridge {
  session: BridgeSessionHealth | { ok: boolean; error?: RuntimeErrorInfo | string };
  plcsim: PlcSimStatus | { ok: boolean; error?: string };
}

export interface MonitorVariable {
  node: string;
  db: string;
  path: string;
  type: string;
  label: string;
  kind: string;
  station: string;
  deviceId?: string;
  location?: string;
}

export interface SourceLocation {
  scl_file: string;
  scl_line: number;
  native_line?: number;
  yaml_file: string;
  yaml_line: number;
  step?: number;
  field?: string;
  device?: string;
  link_id?: string;
  station?: string;
}

export interface MonitorMap {
  build?: {job_id:string; spec_hash:string; project_id:string};
  schema: string;
  opcUa: { defaultNamespace: number; nodeId: string };
  enums: Record<string, Record<string, string>>;
  /** 每个生成的 SCL 行 ↔ 蓝图步骤/字段（诊断反查用）。 */
  sourceMap?: { schema?: string; entries?: SourceLocation[] };
  stations: Array<{
    id: string;
    name: string;
    number?: number;
    role?: string;
    stationType?: string | null;
    location?: string;
    unit: string;
    sequenceDb?: string;
    ports?:Record<string,string>;
    variables?:Record<string,string>;
    devices?:Record<string,{instances:Array<{index:number|null;status:Record<string,string>;commands:Record<string,string>}>}>;
    initialStep?: number;
    faultStep?: number;
    stopStep?: number;
    steps: Array<{ number: number; name: string; toolOn?: boolean; wait?: unknown; handlers: unknown[] }>;
    alarmTable?: Array<{
      component?: string;
      componentNo?: number;
      component_no?: number;
      problem?: string;
      problemNo?: number;
      problem_no?: number;
      stationNo?: string | number;
      stationName?: string;
      step?: number | null;
      where?: string;
      device?: string;
      deviceId?: string;
      driver?: string;
      physicalLocation?: string;
      extra?: number | string;
      reaction?: number | string;
    }>;
  }>;
  locations?: Record<string, string>;
  deviceIndex?: Record<string, {
    deviceId: string;
    location: string;
    station: string;
    stationNumber?: number;
    stationName?: string;
    device: string;
    driver: string;
    label: string;
  }>;
  signals: Record<string, { dir: string; type: string; label: string; address?: string; tag: string; variable: string }>;
  host: { commands: Record<string, string>; task: Record<string, string>; params: Record<string, string>; status: Record<string, string> };
  variables: Record<string, MonitorVariable>;
}

export interface DownloadMessage {
  state?: string;
  text?: string;
}

export interface LiveDriftResult {
  status: "clean" | "drifted" | "unmanaged_plc" | "unreachable" | string;
  reachable: boolean;
  drifted: boolean;
  requires_force_confirm: boolean;
  identity_match: boolean;
  expected_identity: string;
  live_identity: string;
  live_heartbeat?: number | null;
  changed_blocks: string[];
  extra_live_blocks: string[];
  missing_live_blocks: string[];
  summary: string;
  error?: string;
}

export interface DriftCheckBody {
  job_id?: string;
  endpoint?: string;
  binding_id?: string;
  live_block_hashes?: Record<string, string>;
}

export interface DownloadResult {
  ok: boolean;
  /** 失败发生在哪一段：仿真器 / 编译 / 打开工程 / 下载前的准备 / 下载。 */
  stage?:
    | "plcsim"
    | "compile"
    | "open"
    | "simulationSupport"
    | "simulationAddress"
    | "opcUa"
    | "hardwareCompile"
    | "drift_check"
    | "preflight";
  code?: string;
  message?: string;
  drift?: LiveDriftResult;
  plcsim?: PlcSimOperation;
  compile?: { ok: boolean; error?: RuntimeErrorInfo; messages?: unknown[] };
  simulationSupport?: { ok: boolean; enabled?: boolean; changed?: boolean; error?: string | RuntimeErrorInfo };
  softwareCompile?: { ok: boolean; error?: RuntimeErrorInfo };
  /** 下载报 Connect to module failed 时，桥接从 PLCSIM 虚拟网卡直接连实例得到的结论。 */
  connection?: { ok: boolean; stage: string; message?: string } | null;
  download?: {
    ok: boolean;
    state?: string;
    target?: string;
    pcInterface?: string;
    targetInterface?: string;
    messages?: DownloadMessage[];
    errors?: number | string[];
    warnings?: number | string[];
    notes?: string[];
    elapsedSeconds?: number;
    error?: RuntimeErrorInfo;
  };
  opcUaEndpoint?: string;
  opcUa?: { ok: boolean; enabled?: boolean; port?: number; error?: RuntimeErrorInfo };
  hardwareCompile?: { ok: boolean; error?: RuntimeErrorInfo; messages?: unknown[] };
  cpuAddress?: { ip?: string; mask?: string; originalIp?: string; originalMask?: string } | null;
  simulationAddress?: { ip: string; mask: string };
  plcSimInstance?: PlcSimInstance | null;
}

export interface RuntimeSessionStatus {
  ok: boolean;
  connected: boolean;
  endpoint?: string;
  mode?: string;
  server?: { namespace?: number; name?: string; warning?: string };
  variables?: number;
  lastError?: string | null;
  project?: { id: string } | null;
}

export interface RuntimeNamedValue {
  code: number | null;
  name: string | null;
}

export interface RuntimeBlockedBy {
  variable: string | null;
  label?: string | null;
  type?: string | null;
  value: unknown;
  known: boolean;
  deviceId?: string;
  location?: string;
  expected?: string;
}

export interface RuntimeResolvedAlarm {
  active?: boolean;
  stationNo?: number | string | null;
  stationId?: string;
  stationName?: string;
  step?: number | null;
  where?: string | null;
  componentNo?: number | string | null;
  problemNo?: number | string | null;
  component?: string;
  problem?: string;
  extra?: number | string | null;
  device?: string;
  deviceId?: string;
  driver?: string;
  physicalLocation?: string;
  reaction?: string | null;
  summary?: string;
}

export interface RuntimeStepState {
  number: number;
  name: string;
  current: boolean;
  waitSatisfied: boolean | null;
  hasNext: boolean;
  handlers: Array<{ goto?: number | null; call?: string | null; satisfied: boolean | null }>;
  timeoutMs?: number | null;
}

export interface RuntimeStationState {
  id: string;
  name: string;
  number?: number;
  role?: string;
  location?: string;
  unit: string;
  step: { number: number | null; name: string | null; state: number | null };
  job: number | null;
  stepElapsedMs: number | null;
  waitStableMs: number | null;
  mode: RuntimeNamedValue;
  unitState: RuntimeNamedValue;
  previousState: RuntimeNamedValue;
  fault: boolean | null;
  blockCode: number | null;
  alarmActive: boolean | null;
  firstAlarm: Record<string, unknown>;
  resolvedAlarm?: RuntimeResolvedAlarm | null;
  blocked: boolean;
  blockedBy: RuntimeBlockedBy[];
  waitUnknown?: boolean;
  missingVariables?: RuntimeBlockedBy[];
  steps: RuntimeStepState[];
  guards: Array<{ goto?: number | null; call?: string | null; satisfied: boolean | null }>;
  commands: Record<string, unknown>;
}

export interface RuntimeSnapshot {
  verification?: {verified:boolean;reason:string;build?:{job_id:string; spec_hash:string; project_id:string}};
  timeline?: {at:string;summary:string;station?:string;step?:number}[];
  ok: boolean;
  connected?: boolean;
  /** 未连接时的原因（not_connected）。 */
  reason?: string;
  session?: {
    connected: boolean;
    endpoint: string;
    mode: string;
    server?: { namespace?: number; name?: string; warning?: string };
    variables: number;
    lastError?: string | null;
  };
  project?: { id: string; endpoint: string };
  enums?: Record<string, Record<string, string>>;
  stations?: RuntimeStationState[];
  /** 监控映射表登记的全部变量（键是 "DB".Member 形式的绝对操作数）。 */
  values?: Record<string, unknown>;
  at?: string;
}

export interface MonitorValue {
  value: unknown;
  good: boolean;
  timestamp: string;
}

// ---------------------------------------------------------------- 接口调用

/**
 * 网关的调试接口在 HTTP 200 里也会用 `{ok:false, data|error}` 报业务失败，
 * requestPlc 会把它当异常抛出——这里只对 HTTP 200 把载荷原样取出交给调用方，真正的非 2xx HTTP 错误照常抛 GatewayError。
 */
export async function runtimePayload<T>(path: string, init?: RequestInit): Promise<T> {
  try {
    return await requestPlc<T>(path, init);
  } catch (err) {
    if (err instanceof GatewayError && err.status === 200) {
      const body = err.body as { data?: T; error?: T; reason?: string } | null;
      if (body && typeof body === "object") {
        if ("data" in body && body.data !== undefined) return body.data;
        if ("error" in body && body.error !== undefined) return body.error;
        if ("reason" in body) return body as T;
      }
    }
    throw err;
  }
}

function post(body: unknown): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

function projectPath(projectId: string, suffix: string): string {
  return [RUNTIME_API, "projects", encodeURIComponent(projectId), suffix].join("/");
}

export function fetchBridgeStatus(): Promise<RuntimeBridge> {
  return runtimePayload<RuntimeBridge>([RUNTIME_API, "bridge"].join("/"));
}

export function fetchPlcSimStatus(): Promise<PlcSimStatus> {
  return runtimePayload<PlcSimStatus>([RUNTIME_API, "plcsim"].join("/"));
}

export function startPlcSim(body: { name?: string; article?: string; network_mode?: string; adapter?: string } = {}): Promise<PlcSimOperation> {
  return runtimePayload<PlcSimOperation>([RUNTIME_API, "plcsim", "start"].join("/"), post(body));
}

export function operatePlcSim(
  action: PlcSimAction,
  options: { ip?: string; mask?: string; gateway?: string } = {},
): Promise<PlcSimOperation> {
  return runtimePayload<PlcSimOperation>([RUNTIME_API, "plcsim", "operate"].join("/"), post({ action, ...options }));
}

/** 经仿真器 API 读一个标签（只读；联调 OPC UA 之前的旁证通道）。 */
export function readPlcSimTag(tag: string, dataType = ""): Promise<PlcSimReadResult> {
  return runtimePayload<PlcSimReadResult>([RUNTIME_API, "plcsim", "read"].join("/"), post({ tag, data_type: dataType }));
}

export function fetchMonitorMap(projectId: string, jobId=""): Promise<MonitorMap> {
  return runtimePayload<MonitorMap>(projectPath(projectId, "map")+(jobId?"?job_id="+encodeURIComponent(jobId):""));
}

export function fetchOnlineConfig(projectId: string, jobId: string): Promise<unknown> {
  const query = new URLSearchParams({ job_id: jobId }).toString();
  return runtimePayload<unknown>([projectPath(projectId, "online"), "config"].join("/") + "?" + query);
}

export function fetchOnlineScan(projectId: string, jobId: string): Promise<unknown> {
  const query = new URLSearchParams({ job_id: jobId }).toString();
  return runtimePayload<unknown>([projectPath(projectId, "online"), "scan"].join("/") + "?" + query);
}

export type DeliveryReview={project_id:string;job_id:string;spec_hash:string;source:string;archive:string;digest:string;unbound:string[];blockers:string[];notices:string[];ticket?:string;expires_in?:number;drift?:LiveDriftResult};
export function reviewDelivery(projectId:string, body:Omit<DownloadToPlcBody,"confirm">):Promise<DeliveryReview>{
 return runtimePayload<DeliveryReview>(projectPath(projectId,"delivery-check"),post(body));
}

export function checkLiveDrift(projectId: string, body: DriftCheckBody = {}): Promise<LiveDriftResult> {
  return runtimePayload<LiveDriftResult>(projectPath(projectId, "drift-check"), post(body));
}

export interface DownloadToPlcBody {
  ticket?:string;
  instance_name?:string;
  job_id: string;
  /** 下载会改写 PLC，只能由人触发：类型上强制调用方显式写出 confirm: true。 */
  confirm: true;
  target?: "plcsim" | "device";
  acknowledge_drift?: boolean;
  drift_endpoint?: string;
  pc_interface?: string;
  target_interface?: string;
  target_address?: string;
  simulation_address?: { ip: string; mask: string };
  enable_opc_ua?: boolean;
}

export function downloadToPlc(projectId: string, body: DownloadToPlcBody): Promise<DownloadResult> {
  return runtimePayload<DownloadResult>(projectPath(projectId, "download"), post(body));
}

export interface ConnectMonitorBody {
  job_id?: string;
  endpoint?: string;
  namespace?: number;
  username?: string;
  password?: string;
  interval_ms?: number;
}

export interface ConnectMonitorResult {
  ok: boolean;
  connected?: boolean;
  code?: string;
  message?: string;
  endpoint?: string;
  namespace?: number;
  variables?: number;
  subscription?: { mode: string; variables: number; intervalMs: number };
}

export function connectMonitor(projectId: string, body: ConnectMonitorBody = {}): Promise<ConnectMonitorResult> {
  return runtimePayload<ConnectMonitorResult>(projectPath(projectId, "connect"), post(body));
}

export function fetchMonitorSession(): Promise<RuntimeSessionStatus> {
  return runtimePayload<RuntimeSessionStatus>([RUNTIME_API, "session"].join("/"));
}

export function disconnectMonitor(): Promise<{ ok: boolean; connected: boolean }> {
  return runtimePayload<{ ok: boolean; connected: boolean }>([RUNTIME_API, "disconnect"].join("/"), post({}));
}

export function fetchSnapshot(): Promise<RuntimeSnapshot> {
  return runtimePayload<RuntimeSnapshot>([RUNTIME_API, "snapshot"].join("/"));
}

/** 变量监视表的一次读取：任意合法符号路径（"DB".Member）。 */
export function fetchValues(nodes: string[]): Promise<{ ok: boolean; values: Record<string, MonitorValue> }> {
  const query = new URLSearchParams();
  for (const node of nodes) query.append("node", node);
  return runtimePayload<{ ok: boolean; values: Record<string, MonitorValue> }>(
    [RUNTIME_API, "values"].join("/") + "?" + query.toString(),
  );
}

// ---------------------------------------------------------------- 快照 → 画布扫描态

export type LiveScan = CellReplay["trace"][number];
type Provider = ConditionTrace["providers"][number];

/**
 * 画布判断一个工站是否“阻塞等待”的唯一规则：在线快照带网关算好的 `blocked`（步在跑、等待条件为假），
 * 有它就用它；回放数据没有这个字段，沿用旧规则——等待条件为假或未知。
 */
export function scanStationBlocked(scan: LiveScan["stations"][string] | undefined): boolean {
  if (!scan) return false;
  if (scan.blocked !== undefined) return scan.blocked;
  return scan.condition?.observed === false || scan.condition?.observed === null;
}

/**
 * 把网关的一条阻塞变量还原成画布“追查”按钮要的提供者：信号 / 端口 / 上位机 / 设备引脚 / 工站内部量。
 * 引用格式与回放追踪保持一致，所以 locate() 不需要区分回放与在线。
 */
export function providerOf(
  entry: { variable?: string | null; label?: string | null },
  map: MonitorMap | null | undefined,
  project: BlueprintProject | null | undefined,
  stationId: string,
): Provider | null {
  const key = entry.variable;
  if (!key) return null;
  // 映射表里没有登记这个变量 → 给不出可定位的引用，宁可不显示追查按钮。
  const info = map?.variables?.[key];
  if (!info) return null;
  const path = info.path ?? "";
  const tail = path ? path.slice(path.lastIndexOf(".") + 1) : path;
  if (info?.kind === "signal") {
    return { reference: `IO.${tail}`, source: info.label || tail, endpoint: `IO.${tail}` };
  }
  if (info?.kind === "host" || info?.kind === "param") {
    return { reference: `Host.${tail}`, source: "上位机接口", endpoint: `Host.${tail}` };
  }
  if (info?.kind === "port") {
    // 输入端口读的是 Relations 里的 "<提供者工站>_<提供者端口>"（S2_Ready）；沿连线回到本站的端口名。
    // 输出端口是自己的 o_port_X。
    const tail = path.slice(path.lastIndexOf(".") + 1);
    const member = info.db === "Relations" ? tail : tail.replace(/^o_port_/, "");
    const links = Object.values(project?.links || {}) as StationLink[];
    const link = info.db === "Relations"
      ? links.find((item) => item.source === member.replace("_", ".") && item.target.startsWith(`${stationId}.`))
      : links.find((item) => item.source === `${stationId}.${member}`);
    const portName = link ? (info.db === "Relations" ? link.target.split(".")[1] : member) : member.replace(/^\w+_/, "");
    return {
      reference: `Port.${portName}`,
      source: link ? link.source.split(".")[0] : stationId,
      endpoint: link ? link.source : `${stationId}.${portName}`,
    };
  }
  // 设备引脚：<EM>_ControlNodes.Dock[2].commands.Open → Dock[2].Open
  const parts = path.split(".");
  const pinIndex = parts.indexOf("commands") >= 0 ? parts.indexOf("commands") : parts.indexOf("status");
  if (pinIndex > 0) {
    const device = parts.slice(0, pinIndex).join(".");
    const reference = `${device}.${parts.slice(pinIndex + 1).join(".")}`;
    return { reference, source: device.replace(/\[\d*\]$/, ""), endpoint: reference };
  }
  // 步序 / 计时 / Unit / 协同 / 诊断 / 报警：工站内部量。
  const reference = `${stationId}.${path || key}`;
  return { reference, source: stationId, endpoint: reference };
}

function currentStepOf(state: RuntimeStationState): RuntimeStepState | undefined {
  const number = state.step?.number;
  return typeof number === "number" ? state.steps.find((step) => step.number === number) : undefined;
}

function alarmText(state: RuntimeStationState, map?: MonitorMap | null): string {
  if (state.resolvedAlarm?.summary) return state.resolvedAlarm.summary;
  const first = state.firstAlarm || {};
  const hasFault = state.alarmActive === true || first.active === true || state.fault === true || state.step?.state === 2;
  if (!hasFault) return "";
  const stationMeta = map?.stations?.find((item) => item.id === state.id);
  const table = stationMeta?.alarmTable || [];
  const component = first.component ?? first.station ?? "?";
  const problem = first.problem ?? "?";
  const hasMatch = table.some((item) => {
    const compNo = item.componentNo ?? item.component;
    const probNo = item.problemNo ?? item.problem;
    return (
      (compNo !== undefined && Number(compNo) === Number(component)) ||
      (probNo !== undefined && Number(probNo) === Number(problem))
    );
  });
  if (hasMatch) {
    const resolved = describeAlarm(first, map, state.id, state.resolvedAlarm);
    if (resolved) return `报警 ${resolved}`;
  }
  const extra = first.extra === undefined || first.extra === null || first.extra === 0 ? "" : `，附加码 ${String(first.extra)}`;
  return `报警 执行元件 ${String(component)} / 问题 ${String(problem)}${extra}`;
}

/** 阻塞变量 → 追查按钮用的提供者列表（去重，顺序即变量顺序）。 */
export function providersOf(
  blockedBy: RuntimeBlockedBy[] | undefined,
  map: MonitorMap | null | undefined,
  project: BlueprintProject | null | undefined,
  stationId: string,
): Provider[] {
  const seen = new Set<string>();
  const result: Provider[] = [];
  for (const entry of blockedBy || []) {
    const provider = providerOf(entry, map, project, stationId);
    if (!provider) continue;
    const key = `${provider.reference}|${provider.endpoint}`;
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(provider);
  }
  return result;
}

/**
 * 实时快照 → 蓝图画布的扫描态。画布按 `stations[工站].step / state / condition.observed` 点亮当前步、
 * 标出故障与阻塞；这里把网关求好的状态翻成同一形态，所以在线监控和回放共用一套画布渲染。
 * `blocked` 是网关按“步骤在运行、等待条件为假”算出的结论，画布优先用它；回放数据没有这个字段。
 */
export function toLiveScan(
  snapshot: RuntimeSnapshot,
  project: BlueprintProject | null | undefined,
  map: MonitorMap | null | undefined,
  tick = 0,
): LiveScan | null {
  if (!snapshot || !snapshot.ok || !Array.isArray(snapshot.stations)) return null;
  const stations: LiveScan["stations"] = {};
  for (const state of snapshot.stations) {
    const station = project?.stations.find((item) => item.station === state.id);
    const number = state.step?.number;
    const step = typeof number === "number" ? station?.steps.find((item) => item.step === number) : undefined;
    const runtimeStep = currentStepOf(state);
    const observed = runtimeStep ? runtimeStep.waitSatisfied : null;
    const blockedBy = state.blockedBy || [];
    const fault = state.fault === true || state.step?.state === 2;
    const atInitial = typeof number === "number" && station !== undefined && station.initial_step === number;
    const metadata=map?.stations?.find(st=>st.id===state.id);
    const observations: Record<string,unknown>={Step:number};
    function bind(prefix:string, entries?:Record<string,string>){
      for(const [key,path] of Object.entries(entries||{})){
        const raw=snapshot.values?.[path];
        if(raw!=null)observations[prefix+key]=raw;
      }
    }
    bind("Port.",metadata?.ports);
    bind("",metadata?.variables);
    bind("Host.",map?.host?.commands);
    bind("Host.",map?.host?.task);
    bind("Param.",map?.host?.params);
    for(const [name,device] of Object.entries(metadata?.devices??{})){
      for(const instance of device.instances){
        const prefix=name+(instance.index==null?"":"["+instance.index+"]")+".";
        bind(prefix,instance.status);bind(prefix+"commands.",instance.commands);
      }
    }
    for(const [key,signal] of Object.entries(map?.signals??{})){
      if(snapshot.values?.[signal.variable]!=null) observations["IO."+key]=snapshot.values[signal.variable];
    }
    stations[state.id] = {
      observations,
      step: typeof number === "number" ? number : -1,
      name: state.step?.name || step?.name || "",
      state: fault ? "fault" : atInitial ? "idle" : "running",
      alarm: alarmText(state, map),
      tool_on: step ? step.tool_on : false,
      actions: [],
      ports: {},
      blocked: state.blocked === true,
      condition: {
        expression: step ? step.wait || (step.after ? `保持 ${step.after}` : "TRUE") : runtimeStep?.name || "等待条件",
        step: typeof number === "number" ? number : -1,
        expected: true,
        observed,
        missing: (state.missingVariables || blockedBy.filter((entry) => !entry.known)).map((entry) => entry.variable || ""),
        providers: providersOf(blockedBy, map, project, state.id),
      },
    };
  }
  return { scan: tick, stations, links: {} };
}

/** 变量监视表的一行：登记信息 + 实时值。 */
export interface WatchRow {
  /** "DB".Member 形式的绝对操作数，同时是节点路径。 */
  node: string;
  db: string;
  path: string;
  type: string;
  label: string;
  kind: string;
  station: string;
  deviceId?: string;
  location?: string;
  value: unknown;
  known: boolean;
}

/** 把监控映射表和快照里的值拼成监视表；未读到的值 known=false。 */
export function watchRows(map: MonitorMap | null | undefined, snapshot: RuntimeSnapshot | null): WatchRow[] {
  if (!map?.variables) return [];
  const values = snapshot?.ok ? snapshot.values || {} : {};
  return Object.keys(map.variables)
    .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))
    .map((node) => {
      const info = map.variables[node];
      return {
        node,
        db: info.db,
        path: info.path,
        type: info.type,
        label: info.label,
        kind: info.kind,
        station: info.station,
        deviceId: info.deviceId || "",
        location: info.location || "",
        value: values[node],
        known: snapshot?.ok === true && Object.prototype.hasOwnProperty.call(values, node),
      };
    });
}

/** 监视表的过滤：先按类别，再按文本（DB / 路径 / 标签 / 类型 / 工站 / 设备编号 / 物理位置），大小写不敏感。 */
export function filterWatchRows(rows: WatchRow[], query: string, kind = ""): WatchRow[] {
  const needle = query.trim().toLowerCase();
  return rows.filter((row) => {
    if (kind && row.kind !== kind) return false;
    if (!needle) return true;
    const haystack = [row.node, row.db, row.path, row.label, row.type, row.station, row.deviceId || "", row.location || ""]
      .join(" ")
      .toLowerCase();
    return haystack.indexOf(needle) >= 0;
  });
}

export function formatRuntimeValue(value: unknown): string {
  if (value === undefined) return "—";
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "TRUE" : "FALSE";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toFixed(3);
  if (typeof value === "string") return value || "∅";
  return JSON.stringify(value);
}

export interface PlcSimSummary {
  tone: "ok" | "warn" | "off";
  /** 状态栏用的短语。 */
  label: string;
  /** 带实例名、地址、网卡的完整说明。 */
  text: string;
}

/** 仿真实例的状态一句话；关机（Off）的实例仍注册着，可以重新启动。 */
export function summarizePlcSim(status: PlcSimStatus | null | undefined): PlcSimSummary {
  if (!status) return { tone: "off", label: "桥接连接中…", text: "正在读取仿真器状态…" };
  if (!status.ok) {
    return { tone: "warn", label: "仿真器不可用", text: status.error?.message || "PLCSIM API 不可用" };
  }
  const held = status.heldInstance;
  if (!held) {
    return { tone: "off", label: "仿真实例未启动", text: `PLCSIM ${status.version || ""} 就绪，仿真实例未启动`.replace("  ", " ") };
  }
  const ip = (held.ips || []).filter((item) => item && item !== "0.0.0.0").join(", ");
  const adapter = held.mappedAdapter ? ` · 网卡 ${held.mappedAdapter}` : "";
  if (isInstanceOff(held)) {
    return { tone: "off", label: "仿真实例已关机", text: `实例 ${held.name} 已关机（仍注册，可重新启动）${adapter}` };
  }
  return {
    tone: "ok",
    label: "仿真实例在运行",
    text: `实例 ${held.name} · ${held.state || "未知"}${ip ? ` · ${ip}` : " · 地址未配置"}${adapter}`,
  };
}

/** PLCSIM 里 Off 的实例还在注册表里但没有上电：下载前要重新启动，也连不上。 */
export function isInstanceOff(instance: PlcSimInstance | null | undefined): boolean {
  return Boolean(instance) && String(instance?.state || "").trim().toLowerCase() === "off";
}

/** 实例当前有没有可连的地址（下载后才有）。 */
export function instanceAddressed(instance: PlcSimInstance | null | undefined): boolean {
  return Boolean(instance) && !isInstanceOff(instance) && (instance?.ips || []).some((ip) => ip && ip !== "0.0.0.0");
}

// ---------------------------------------------------------------- 诊断反查：蓝图元素 → 生成的块代码

const FIELD_LABELS: Record<string, string> = {
  step: "步骤入口", do: "进入时执行", then: "每扫描执行", wait: "等待条件", when: "条件处理", after: "保持计时",
  next: "跳转下一步", call: "调用序列", return: "返回", timeout: "超时处理", timeout_ms: "超时时间", on_timeout: "超时去向",
  guards: "守卫", alarm: "报警", output: "输出", engine: "步序引擎",
};

export const fieldLabel = (field: string | undefined): string => FIELD_LABELS[field || ""] || field || "代码";

export interface StepSourceLine {
  field: string;
  label: string;
  file: string;
  line: number;
}

/** 一个步骤在生成的步序块里落在哪些行：按字段取第一行（等待条件、进入时执行、每扫描执行……）。 */
export function stepSourceLines(map: MonitorMap | null | undefined, stationId: string, step: number | null | undefined): StepSourceLine[] {
  const entries = map?.sourceMap?.entries || [];
  if (typeof step !== "number") return [];
  const result: StepSourceLine[] = [];
  const seen = new Set<string>();
  for (const entry of entries) {
    if (entry.step !== step || !entry.scl_file.includes(`_${stationId}_Sequence`)) continue;
    const field = entry.field || "step";
    if (seen.has(field)) continue;
    seen.add(field);
    result.push({ field, label: fieldLabel(entry.field), file: entry.scl_file, line: entry.scl_line });
  }
  return result;
}

export interface SclExcerpt {
  file: string;
  from: number;
  to: number;
  lines: { number: number; text: string; hit: boolean }[];
}

/** 生成代码的节选：目标行前后各 radius 行，带行号，目标行高亮。 */
export function sclExcerpt(
  scl: Record<string, string> | null | undefined,
  file: string,
  line: number,
  radius = 8,
): SclExcerpt | null {
  const source = scl?.[file];
  if (source === undefined || !Number.isFinite(line) || line < 1) return null;
  const all = source.split("\n");
  if (line > all.length) return null;
  const from = Math.max(1, line - radius);
  const to = Math.min(all.length, line + radius);
  return {
    file,
    from,
    to,
    lines: all.slice(from - 1, to).map((text, index) => ({ number: from + index, text, hit: from + index === line })),
  };
}

/** 首出故障的可读描述：优先采用网关定位（含设备 ID 与物理位置），其次经监控映射表翻译。 */
export function describeAlarm(
  firstAlarm: Record<string, unknown> | null | undefined,
  map: MonitorMap | null | undefined,
  stationId: string,
  resolvedAlarm?: RuntimeResolvedAlarm | null,
): string {
  if (resolvedAlarm?.summary) return resolvedAlarm.summary;
  const component = firstAlarm?.component;
  const problem = firstAlarm?.problem;
  if (component === undefined || component === null) return "";
  const stationMeta = map?.stations?.find((item) => item.id === stationId);
  const table = stationMeta?.alarmTable || [];
  const stationNo = firstAlarm?.station;
  const match =
    table.find(
      (item) =>
        (item.componentNo ?? item.component_no) === Number(component) &&
        (item.problemNo ?? item.problem_no) === Number(problem) &&
        (stationNo === undefined || stationNo === null || String(item.stationNo ?? "") === String(stationNo)),
    ) ||
    table.find(
      (item) =>
        (item.componentNo ?? item.component_no) === Number(component) &&
        (item.problemNo ?? item.problem_no) === Number(problem),
    );
  const componentName =
    match?.component ||
    table.find((item) => (item.componentNo ?? item.component_no) === Number(component))?.component;
  const problemName =
    match?.problem ||
    table.find((item) => (item.problemNo ?? item.problem_no) === Number(problem))?.problem;
  const deviceId = match?.deviceId || "";
  const location =
    match?.physicalLocation ||
    (stationNo !== undefined && stationNo !== null ? map?.locations?.[String(stationNo)] : undefined) ||
    stationMeta?.location ||
    "";
  const prefix =
    deviceId && location
      ? `[${deviceId} @ ${location}] `
      : deviceId
        ? `[${deviceId}] `
        : location
          ? `[${location}] `
          : "";
  const extra = firstAlarm?.extra === undefined || firstAlarm?.extra === null || firstAlarm?.extra === 0 ? "" : `，附加码 ${String(firstAlarm.extra)}`;
  return `${prefix}元件 ${componentName || String(component)} / ${problemName ? `${problemName} (${String(problem)})` : `问题 ${String(problem ?? "?")}`}${extra}`;
}
