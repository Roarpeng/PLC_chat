/**
 * 调试运行的状态与动作：桥接/仿真器状态、下载、OPC UA 会话，以及每秒一次的快照 → 蓝图实时扫描态。
 *
 * 下载分两步：`requestDownload(jobId)` 只是记下“等待确认”，面板据此弹出二次确认框；
 * 真正发请求的是 `confirmDownload()`，也只有它会把 confirm=true 交给网关。AI 侧没有别的入口。
 * 监控只读：这里没有写变量的动作。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { GatewayError } from "../lib/plcGateway";
import type { BlueprintProject } from "./stationWorkspace";
import * as api from "./runtimeDebug";

const SNAPSHOT_INTERVAL_MS = 1000;
const STATUS_INTERVAL_MS = 5000;

/** 等待用户二次确认的一次下载：下载到哪、哪个构建，确认框原样展示。 */
export interface PendingDownload {
  review?:api.DeliveryReview;
  instanceName?:string;
  jobId: string;
  target: "plcsim" | "device";
  /** 真机：PLC 的 IP 地址；也是确认框里展示给人的目标。 */
  targetAddress?: string;
  /** 真机：本机网卡名过滤（多网卡机器上选走哪块网卡）。 */
  pcInterface?: string;
}

export interface RuntimeDebugController {
  bridge: api.RuntimeBridge | null;
  plcsim: api.PlcSimStatus | null;
  session: api.RuntimeSessionStatus | null;
  snapshot: api.RuntimeSnapshot | null;
  map: api.MonitorMap | null;
  mapError: string;
  liveScan: api.LiveScan | null;
  connected: boolean;
  /** 正在执行的动作名（start / download / connect / disconnect / run / stop ...）；空串表示空闲。 */
  working: string;
  error: string;
  notice: string;
  lastDownload: api.DownloadResult | null;
  /** 等待用户二次确认的下载；非空时面板显示确认框。 */
  pendingDownload: PendingDownload | null;
  refreshStatus: () => Promise<void>;
  refreshMap: () => Promise<void>;
  startSim: () => Promise<void>;
  /** 只登记意图并弹出确认框，不发请求。 */
  requestDownload: (pending: PendingDownload) => void;
  cancelDownload: () => void;
  /** 唯一发下载请求的地方：带着 confirm=true 调用网关。 */
  confirmDownload: () => Promise<void>;
  /** 建立监控会话；endpoint 留空用仿真实例地址（真机填 opc.tcp://IP:4840）。 */
  connect: (endpoint?: string, jobId?:string) => Promise<void>;
  disconnect: () => Promise<void>;
  operate: (action: api.PlcSimAction) => Promise<void>;
  clearMessage: () => void;
}

export function messageOf(err: unknown): string {
  if (err instanceof GatewayError) return err.message || "网关请求失败";
  if (err instanceof Error) return err.message;
  return String(err);
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function offlineBridge(reason: string): api.RuntimeBridge {
  return { session: { ok: false, error: reason }, plcsim: { ok: false, error: reason } };
}

/** 下载失败的一句话定位：先说卡在哪一段，再给该段的错误、桥接的连接诊断和环境提示。 */
export function downloadFailureText(result: api.DownloadResult): string {
  const stages: Record<string, string> = {
    plcsim: "启动仿真器",
    compile: "编译",
    open: "打开 TIA 工程",
    simulationSupport: "开启仿真支持",
    simulationAddress: "设置仿真地址",
    opcUa: "开启 OPC UA",
    hardwareCompile: "编译硬件",
  };
  const stage = result.stage ? stages[result.stage] ?? result.stage : "下载";
  const supportError = result.simulationSupport?.error;
  const rawErrors = result.download?.errors;
  const errorText = Array.isArray(rawErrors)
    ? rawErrors.join("；")
    : typeof rawErrors === "number" && rawErrors > 0
      ? `${rawErrors} 个错误`
      : "";
  const detail =
    result.plcsim?.message ||
    result.compile?.error?.message ||
    (typeof supportError === "string" ? supportError : supportError?.message) ||
    result.opcUa?.error?.message ||
    result.hardwareCompile?.error?.message ||
    result.download?.error?.message ||
    result.message ||
    errorText;
  // TIA 的 Connect to module failed 太笼统；桥接直接连实例的结论紧跟在它后面，面板上才看得出是地址问题还是仿真器问题。
  const diagnosis = result.connection?.message ? [result.connection.message] : [];
  return [`下载失败（${stage}）${detail ? `：${detail}` : ""}`, ...diagnosis, ...(result.plcsim?.environmentNotes || [])].join("；");
}

/**
 * @param projectId 蓝图项目 id
 * @param project 画布正在显示的蓝图（步骤表达式、端口连线都取自这里）
 * @param active 用户是否停在“调试运行”这一步；不停在这步时不轮询仿真器状态
 */
export function useRuntimeDebug(
  projectId: string | undefined,
  project: BlueprintProject | null,
  active: boolean,
  visibleHash = "",
): RuntimeDebugController {
  const [bridge, setBridge] = useState<api.RuntimeBridge | null>(null);
  const [session, setSession] = useState<api.RuntimeSessionStatus | null>(null);
  const [received, setSnapshot] = useState<api.RuntimeSnapshot | null>(null);
  const [map, setMap] = useState<api.MonitorMap | null>(null);
  const [mapError, setMapError] = useState("");
  const [tick, setTick] = useState(0);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [lastDownload, setLastDownload] = useState<api.DownloadResult | null>(null);
  const [pendingDownload, setPendingDownload] = useState<PendingDownload | null>(null);
  // 换项目后，上一个项目的会话状态不能残留。
  const owner = useRef(projectId);
  // 最近一次连接用的端点（空串＝仿真实例地址）；重新下载后按它重连。
  const lastEndpoint = useRef("");

  const proof=received?.verification;
  const matches=Boolean(proof?.verified && proof.build?.project_id===projectId && proof.build?.spec_hash===visibleHash && map?.build?.job_id===proof.build?.job_id);
  const snapshot=(()=> {
    if(!received || received.project?.id!==projectId)return null;
    if(matches)return received;
    return {...received,stations:[],verification:proof?.verified ? {...proof,verified:false,reason:"监控快照与当前画布版本不同"}:proof};
  })();
  const connected = Boolean(session?.connected) && snapshot?.ok === true;
  const monitoringJob = received?.project?.id===projectId ? proof?.build?.job_id : undefined;

  const plcsim = useMemo<api.PlcSimStatus | null>(() => {
    const raw = bridge?.plcsim;
    if (!raw) return null;
    if (typeof raw.error === "string") return { ok: false, error: { message: raw.error } };
    return raw as api.PlcSimStatus;
  }, [bridge]);

  const refreshStatus = useCallback(async () => {
    try {
      setBridge(await api.fetchBridgeStatus());
    } catch (err) {
      setBridge(offlineBridge(messageOf(err)));
    }
    try {
      setSession(await api.fetchMonitorSession());
    } catch (err) {
      setSession({ ok: false, connected: false, project: null });
      setError(messageOf(err));
    }
  }, []);

  const refreshMap = useCallback(async () => {
    if (!projectId) return;
    try {
      setMap(await api.fetchMonitorMap(projectId,monitoringJob));
      setMapError("");
    } catch (err) {
      setMap(null);
      setMapError(messageOf(err));
    }
  }, [projectId,monitoringJob,visibleHash]);

  const connect = useCallback(
    async (endpoint?: string, jobId?:string) => {
      if (!projectId) return;
      const target = endpoint !== undefined ? endpoint.trim() : lastEndpoint.current;
      lastEndpoint.current = target;
      setWorking("connect");
      setError("");
      setNotice("");
      try {
        setSnapshot(null);
        const result = await api.connectMonitor(projectId,{endpoint:target,job_id:jobId});
        if (!result.ok) {
          setError(result.message || result.code || "OPC UA 连接失败");
        } else {
          setNotice(`已连接 ${result.endpoint || target}，监控 ${result.variables ?? 0} 个变量（只读）`);
        }
        await refreshStatus();
      } catch (err) {
        setError(messageOf(err));
      } finally {
        setWorking("");
      }
    },
    [projectId, refreshStatus],
  );

  // 进入调试这一步：拉一次桥接/会话状态和监控映射表。
  useEffect(() => {
    if (!active || !projectId) return;
    void refreshStatus();
    void refreshMap();
  }, [active, projectId, refreshStatus, refreshMap]);

  // 换项目：清掉映射与快照，断开旧会话（网关侧只有一条监控会话）。
  useEffect(() => {
    if (owner.current === projectId) return;
    owner.current = projectId;
    setMap(null);
    setSnapshot(null);
    setLastDownload(null);
    setPendingDownload(null);
    setSession((previous) => (previous?.connected ? { ...previous, connected: false } : previous));
    lastEndpoint.current = "";
    void api.disconnectMonitor().catch(() => undefined);
  }, [projectId]);

  // 停在调试这一步时低频刷新仿真器状态（实例可能在 PLCSIM 界面里被外部关掉）。
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const loop = async () => {
      while (!cancelled) {
        await sleep(STATUS_INTERVAL_MS);
        if (cancelled) return;
        try {
          const next = await api.fetchBridgeStatus();
          if (!cancelled) setBridge(next);
        } catch (err) {
          if (!cancelled) setBridge(offlineBridge(messageOf(err)));
        }
      }
    };
    void loop();
    return () => {
      cancelled = true;
    };
  }, [active]);

  // 会话连着：每秒取一次快照（顺序执行，上一个请求没回来不发下一个）。
  useEffect(() => {
    if (!session?.connected) return;
    let cancelled = false;
    const loop = async () => {
      while (!cancelled) {
        try {
          const next = await api.fetchSnapshot();
          if (cancelled) return;
          setSnapshot(next);
          if (next.ok) {
            setTick((count) => count + 1);
            if (next.connected === false) {
              setSession((previous) => (
                previous
                  ? {
                      ...previous,
                      connected: false,
                      lastError: next.session?.lastError ?? previous.lastError,
                    }
                  : previous
              ));
              if (next.session?.lastError) {
                setError(next.session.lastError);
              }
            }
          } else if (next.reason === "not_connected") {
            // 网关侧会话已不在：停下轮询，让界面回到“未连接”。
            setSession((previous) => (previous ? { ...previous, connected: false } : previous));
            return;
          }
        } catch (err) {
          if (cancelled) return;
          setSnapshot({ ok: false, connected: false, reason: "unreachable" });
          setError(messageOf(err));
        }
        await sleep(SNAPSHOT_INTERVAL_MS);
      }
    };
    void loop();
    return () => {
      cancelled = true;
    };
  }, [session?.connected]);

  const liveScan = useMemo(
    () => (connected && snapshot?.verification?.verified ? api.toLiveScan(snapshot, project, map, tick) : null),
    [connected, snapshot, project, map, tick],
  );

  const startSim = useCallback(async () => {
    setWorking("start");
    setError("");
    setNotice("");
    try {
      const result = await api.startPlcSim();
      if (!result.ok) {
        setError([result.message || result.code || "仿真实例启动失败", ...(result.environmentNotes || [])].join("；"));
      } else {
        const name = result.instance?.name || result.requestedName || "";
        setNotice(result.reused ? `已复用仿真实例 ${name}` : `仿真实例 ${name} 已上电，等待下载`);
      }
      await refreshStatus();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setWorking("");
    }
  }, [refreshStatus]);

  const confirmDownload = useCallback(async () => {
    const pending = pendingDownload;
    if (!pending || !projectId || !pending.review?.ticket || pending.review.blockers.length || pending.review.project_id!==projectId) return;
    setPendingDownload(null);
    setWorking("download");
    setError("");
    setNotice("");
    try {
      const body: api.DownloadToPlcBody = { job_id: pending.jobId, confirm: true, target: pending.target,ticket:pending.review.ticket,instance_name:pending.instanceName };
      if (pending.target === "device" && pending.targetAddress?.trim()) {
        body.target_address = pending.targetAddress.trim();
        if (pending.pcInterface?.trim()) body.pc_interface = pending.pcInterface.trim();
      }
      const result = await api.downloadToPlc(projectId, body);
      setLastDownload(result);
      if (result.ok) {
        setNotice(`下载完成${result.opcUaEndpoint ? `，OPC UA 端点 ${result.opcUaEndpoint}` : ""}`);
        await refreshMap();
        // 映射表换了（蓝图改过又重新生成）就要按新表重新订阅。
        if (session?.connected) await connect(undefined,pending.jobId);
      } else {
        setError(downloadFailureText(result));
      }
      await refreshStatus();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setWorking("");
    }
  }, [pendingDownload, projectId, refreshMap, refreshStatus, session?.connected, connect]);

  const disconnect = useCallback(async () => {
    setWorking("disconnect");
    try {
      await api.disconnectMonitor();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setSnapshot(null);
      await refreshStatus();
      setWorking("");
    }
  }, [refreshStatus]);

  const operate = useCallback(
    async (action: api.PlcSimAction) => {
      setWorking(action);
      setError("");
      setNotice("");
      try {
        const result = await api.operatePlcSim(action);
        if (!result.ok) {
          setError([result.message || result.code || "仿真器操作失败", ...(result.environmentNotes || [])].join("；"));
        } else {
          setNotice(`仿真实例已${action === "run" ? "切换到 RUN" : action === "stop" ? "切换到 STOP" : `执行 ${action}`}`);
        }
        await refreshStatus();
      } catch (err) {
        setError(messageOf(err));
      } finally {
        setWorking("");
      }
    },
    [refreshStatus],
  );

  const requestDownload = useCallback(async(pending: PendingDownload) => {
    if(!projectId)return;
    setError(""); setNotice(""); setWorking("preflight");setPendingDownload(null);
    try{
      const review=await api.reviewDelivery(projectId,{job_id:pending.jobId,target:pending.target,
        target_address:pending.targetAddress?.trim(),pc_interface:pending.pcInterface?.trim(),instance_name:pending.instanceName});
      if(owner.current===projectId)setPendingDownload({...pending,review});
    }catch(err){if(owner.current===projectId)setError(messageOf(err))}
    finally{setWorking("")}
  }, [projectId]);

  const cancelDownload = useCallback(() => setPendingDownload(null), []);
  const clearMessage = useCallback(() => {
    setError("");
    setNotice("");
  }, []);

  return {
    bridge, plcsim, session, snapshot, map, mapError, liveScan, connected, working, error, notice,
    lastDownload, pendingDownload,
    refreshStatus, refreshMap, startSim, requestDownload, cancelDownload, confirmDownload, connect, disconnect,
    operate, clearMessage,
  };
}
