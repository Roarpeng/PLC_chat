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
  review?: api.DeliveryReview;
  drift?: api.LiveDriftResult | null;
  driftEndpoint?: string;
  instanceName?: string;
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
  /** 正在执行的动作名（start / download / connect / disconnect / run / stop / drift_check ...）；空串表示空闲。 */
  working: string;
  error: string;
  notice: string;
  lastDownload: api.DownloadResult | null;
  /** 等待用户二次确认的下载；非空时面板显示确认框。 */
  pendingDownload: PendingDownload | null;
  drift: api.LiveDriftResult | null;
  driftAck: boolean;
  setDriftAck: (ack: boolean) => void;
  checkDrift: (options?: { jobId?: string; endpoint?: string }) => Promise<api.LiveDriftResult | null>;
  refreshStatus: () => Promise<void>;
  refreshMap: () => Promise<void>;
  startSim: () => Promise<void>;
  /** 只登记意图并弹出确认框，不发请求。 */
  requestDownload: (pending: PendingDownload) => void | Promise<void>;
  cancelDownload: () => void;
  /** 唯一发下载请求的地方：带着 confirm=true 调用网关。 */
  confirmDownload: () => Promise<void>;
  /** 建立监控会话；endpoint 留空用仿真实例地址（真机填 opc.tcp://IP:4840）。 */
  connect: (endpoint?: string, jobId?: string) => Promise<void>;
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

export function isDriftBlocker(message: string): boolean {
  return (
    message.includes("acknowledge_drift=true") ||
    message.includes("现场程序漂移") ||
    message.includes("程序漂移")
  );
}

export function nonDriftBlockers(review?: api.DeliveryReview | null): string[] {
  return (review?.blockers || []).filter((item) => !isDriftBlocker(item));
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
    drift_check: "现场程序漂移核对",
    preflight: "交付前置核对",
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
  const [drift, setDrift] = useState<api.LiveDriftResult | null>(null);
  const [driftAck, setDriftAck] = useState(false);
  // 换项目后，上一个项目的会话状态不能残留。
  const owner = useRef(projectId);
  // 切换项目时正在断开的旧监控请求；新连接和状态刷新会等待它完成。
  const disconnectingRef = useRef<Promise<void> | null>(null);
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
    const captured = owner.current;
    if (disconnectingRef.current) await disconnectingRef.current;
    if (owner.current !== captured) return;
    try {
      const nextBridge = await api.fetchBridgeStatus();
      if (owner.current !== captured) return;
      setBridge(nextBridge);
    } catch (err) {
      if (owner.current !== captured) return;
      setBridge(offlineBridge(messageOf(err)));
    }
    try {
      const nextSession = await api.fetchMonitorSession();
      if (owner.current !== captured) return;
      setSession(nextSession);
    } catch (err) {
      if (owner.current !== captured) return;
      setSession({ ok: false, connected: false, project: null });
      setError(messageOf(err));
    }
  }, []);

  const refreshMap = useCallback(async () => {
    if (!projectId) return;
    const captured = projectId;
    try {
      const nextMap = await api.fetchMonitorMap(projectId, monitoringJob);
      if (owner.current !== captured) return;
      setMap(nextMap);
      setMapError("");
    } catch (err) {
      if (owner.current !== captured) return;
      setMap(null);
      setMapError(messageOf(err));
    }
  }, [projectId, monitoringJob, visibleHash]);

  const connect = useCallback(
    async (endpoint?: string, jobId?: string) => {
      if (!projectId) return;
      const captured = projectId;
      if (disconnectingRef.current) await disconnectingRef.current;
      if (owner.current !== captured) return;
      const target = endpoint !== undefined ? endpoint.trim() : lastEndpoint.current;
      lastEndpoint.current = target;
      setWorking("connect");
      setError("");
      setNotice("");
      try {
        setSnapshot(null);
        const result = await api.connectMonitor(projectId, { endpoint: target, job_id: jobId });
        if (owner.current !== captured) return;
        if (!result.ok) {
          setError(result.message || result.code || "OPC UA 连接失败");
        } else {
          setNotice(`已连接 ${result.endpoint || target}，监控 ${result.variables ?? 0} 个变量（只读）`);
        }
        await refreshStatus();
      } catch (err) {
        if (owner.current === captured) setError(messageOf(err));
      } finally {
        if (owner.current === captured) setWorking("");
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

  // 换项目：清掉映射与快照，等待断开旧会话（网关侧只有一条监控会话）。
  useEffect(() => {
    if (owner.current === projectId) return;
    owner.current = projectId;
    setMap(null);
    setMapError("");
    setSnapshot(null);
    setLastDownload(null);
    setPendingDownload(null);
    setDrift(null);
    setDriftAck(false);
    setError("");
    setNotice("");
    setSession((previous) => (previous?.connected ? { ...previous, connected: false } : previous));
    lastEndpoint.current = "";
    const p = api
      .disconnectMonitor()
      .then(() => undefined)
      .catch(() => undefined)
      .finally(() => {
        if (disconnectingRef.current === p) disconnectingRef.current = null;
      });
    disconnectingRef.current = p;
  }, [projectId]);

  // 停在调试这一步时低频刷新仿真器状态（实例可能在 PLCSIM 界面里被外部关掉）。
  useEffect(() => {
    if (!active) return;
    const captured = projectId;
    let cancelled = false;
    const loop = async () => {
      while (!cancelled) {
        await sleep(STATUS_INTERVAL_MS);
        if (cancelled || owner.current !== captured) return;
        try {
          const next = await api.fetchBridgeStatus();
          if (!cancelled && owner.current === captured) setBridge(next);
        } catch (err) {
          if (!cancelled && owner.current === captured) setBridge(offlineBridge(messageOf(err)));
        }
      }
    };
    void loop();
    return () => {
      cancelled = true;
    };
  }, [active, projectId]);

  // 会话连着且停留在步骤 5 时：每秒取一次快照（顺序执行，上一个请求没回来不发下一个）。
  useEffect(() => {
    if (!active || !session?.connected) return;
    const captured = projectId;
    let cancelled = false;
    const loop = async () => {
      while (!cancelled) {
        try {
          const next = await api.fetchSnapshot();
          if (cancelled || owner.current !== captured) return;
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
          if (cancelled || owner.current !== captured) return;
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
  }, [active, session?.connected, projectId]);

  const liveScan = useMemo(
    () => (connected && snapshot?.verification?.verified ? api.toLiveScan(snapshot, project, map, tick) : null),
    [connected, snapshot, project, map, tick],
  );

  const startSim = useCallback(async () => {
    const captured = owner.current;
    setWorking("start");
    setError("");
    setNotice("");
    try {
      const result = await api.startPlcSim();
      if (owner.current !== captured) return;
      if (!result.ok) {
        setError([result.message || result.code || "仿真实例启动失败", ...(result.environmentNotes || [])].join("；"));
      } else {
        const name = result.instance?.name || result.requestedName || "";
        setNotice(result.reused ? `已复用仿真实例 ${name}` : `仿真实例 ${name} 已上电，等待下载`);
      }
      await refreshStatus();
    } catch (err) {
      if (owner.current === captured) setError(messageOf(err));
    } finally {
      if (owner.current === captured) setWorking("");
    }
  }, [refreshStatus]);

  const checkDrift = useCallback(
    async (options: { jobId?: string; endpoint?: string } = {}): Promise<api.LiveDriftResult | null> => {
      if (!projectId) return null;
      const captured = projectId;
      setWorking("drift_check");
      setError("");
      setNotice("");
      setDriftAck(false);
      try {
        const result = await api.checkLiveDrift(projectId, {
          job_id: options.jobId || "",
          endpoint: options.endpoint?.trim() || "",
        });
        if (owner.current !== captured) return null;
        setDrift(result);
        if (result.status === "clean") {
          setNotice(result.summary);
        }
        return result;
      } catch (err) {
        if (owner.current === captured) setError(messageOf(err));
        return null;
      } finally {
        if (owner.current === captured) setWorking("");
      }
    },
    [projectId],
  );

  const confirmDownload = useCallback(async () => {
    const pending = pendingDownload;
    if (!pending || !projectId || !pending.review || pending.review.project_id !== projectId) return;
    if (nonDriftBlockers(pending.review).length > 0) return;
    const activeDrift = pending.drift ?? drift;
    if (pending.target === "device" && activeDrift?.requires_force_confirm && !driftAck) {
      setError("检测到真机程序漂移或未知基线，请先勾选确认覆盖下载");
      return;
    }
    const captured = projectId;
    setWorking("download");
    setError("");
    setNotice("");
    try {
      let reviewToUse = pending.review;
      const needsAckTicketRefresh =
        pending.target === "device" &&
        (!reviewToUse.ticket || reviewToUse.blockers.some(isDriftBlocker));
      if (needsAckTicketRefresh) {
        if (!driftAck) {
          setError("请先勾选确认覆盖真机现场程序");
          return;
        }
        reviewToUse = await api.reviewDelivery(projectId, {
          job_id: pending.jobId,
          target: pending.target,
          target_address: pending.targetAddress?.trim(),
          pc_interface: pending.pcInterface?.trim(),
          instance_name: pending.instanceName,
          acknowledge_drift: true,
          drift_endpoint: pending.driftEndpoint?.trim() || undefined,
        });
        if (owner.current !== captured) return;
        if (reviewToUse.drift) setDrift(reviewToUse.drift);
        if (reviewToUse.blockers.length > 0 || !reviewToUse.ticket) {
          setPendingDownload({
            ...pending,
            review: reviewToUse,
            drift: reviewToUse.drift ?? activeDrift,
          });
          setError(reviewToUse.blockers.join("；") || "交付核对未签发单次下载凭据");
          return;
        }
      }
      if (!reviewToUse.ticket) return;

      setPendingDownload(null);
      const body: api.DownloadToPlcBody = {
        job_id: pending.jobId,
        confirm: true,
        target: pending.target,
        ticket: reviewToUse.ticket,
        instance_name: pending.instanceName,
      };
      if (pending.target === "device") {
        if (pending.targetAddress?.trim()) body.target_address = pending.targetAddress.trim();
        if (pending.pcInterface?.trim()) body.pc_interface = pending.pcInterface.trim();
        body.acknowledge_drift = driftAck;
        if (pending.driftEndpoint?.trim()) {
          body.drift_endpoint = pending.driftEndpoint.trim();
        } else if (pending.targetAddress?.trim()) {
          body.drift_endpoint = `opc.tcp://${pending.targetAddress.trim()}:4840`;
        }
      }
      const result = await api.downloadToPlc(projectId, body);
      if (owner.current !== captured) return;
      setLastDownload(result);
      if (result.ok) {
        setDriftAck(false);
        setNotice(`下载完成${result.opcUaEndpoint ? `，OPC UA 端点 ${result.opcUaEndpoint}` : ""}`);
        await refreshMap();
        // 映射表换了（蓝图改过又重新生成）就要按新表重新订阅。
        if (session?.connected) await connect(undefined, pending.jobId);
      } else {
        if (result.stage === "drift_check" && result.drift) {
          setDrift(result.drift);
        }
        setError(downloadFailureText(result));
      }
      await refreshStatus();
    } catch (err) {
      if (owner.current === captured) setError(messageOf(err));
    } finally {
      if (owner.current === captured) setWorking("");
    }
  }, [pendingDownload, projectId, drift, driftAck, refreshMap, refreshStatus, session?.connected, connect]);

  const disconnect = useCallback(async () => {
    const captured = owner.current;
    setWorking("disconnect");
    try {
      await api.disconnectMonitor();
    } catch (err) {
      if (owner.current === captured) setError(messageOf(err));
    } finally {
      if (owner.current === captured) {
        setSnapshot(null);
        await refreshStatus();
        setWorking("");
      }
    }
  }, [refreshStatus]);

  const operate = useCallback(
    async (action: api.PlcSimAction) => {
      const captured = owner.current;
      setWorking(action);
      setError("");
      setNotice("");
      try {
        const result = await api.operatePlcSim(action);
        if (owner.current !== captured) return;
        if (!result.ok) {
          setError([result.message || result.code || "仿真器操作失败", ...(result.environmentNotes || [])].join("；"));
        } else {
          setNotice(`仿真实例已${action === "run" ? "切换到 RUN" : action === "stop" ? "切换到 STOP" : `执行 ${action}`}`);
        }
        await refreshStatus();
      } catch (err) {
        if (owner.current === captured) setError(messageOf(err));
      } finally {
        if (owner.current === captured) setWorking("");
      }
    },
    [refreshStatus],
  );

  const requestDownload = useCallback(async (pending: PendingDownload) => {
    if (!projectId) return;
    const captured = projectId;
    setError("");
    setNotice("");
    setWorking("preflight");
    setPendingDownload(null);
    setDrift(null);
    setDriftAck(false);
    try {
      const driftEndpoint =
        pending.driftEndpoint?.trim() ||
        (pending.targetAddress?.trim() ? `opc.tcp://${pending.targetAddress.trim()}:4840` : "");
      const reviewPromise = api.reviewDelivery(projectId, {
        job_id: pending.jobId,
        target: pending.target,
        target_address: pending.targetAddress?.trim(),
        pc_interface: pending.pcInterface?.trim(),
        instance_name: pending.instanceName,
        acknowledge_drift: false,
        drift_endpoint: pending.target === "device" ? driftEndpoint || undefined : undefined,
      });
      const driftPromise =
        pending.target === "device"
          ? api
              .checkLiveDrift(projectId, {
                job_id: pending.jobId,
                endpoint: driftEndpoint,
              })
              .catch((err): api.LiveDriftResult => ({
                status: "unreachable",
                reachable: false,
                drifted: true,
                requires_force_confirm: true,
                identity_match: false,
                expected_identity: "",
                live_identity: "",
                changed_blocks: [],
                extra_live_blocks: [],
                missing_live_blocks: [],
                summary: `无法完成现场程序漂移核对：${messageOf(err)}`,
                error: messageOf(err),
              }))
          : Promise.resolve(null);
      const [review, driftResult] = await Promise.all([reviewPromise, driftPromise]);
      if (owner.current !== captured) return;
      const effectiveDrift = review.drift ?? driftResult;
      setDrift(effectiveDrift);
      setPendingDownload({ ...pending, driftEndpoint, review, drift: effectiveDrift });
    } catch (err) {
      if (owner.current === captured) setError(messageOf(err));
    } finally {
      if (owner.current === captured) setWorking("");
    }
  }, [projectId]);

  const cancelDownload = useCallback(() => {
    setPendingDownload(null);
    setDriftAck(false);
  }, []);
  const clearMessage = useCallback(() => {
    setError("");
    setNotice("");
  }, []);

  return {
    bridge, plcsim, session, snapshot, map, mapError, liveScan, connected, working, error, notice,
    lastDownload, pendingDownload, drift, driftAck, setDriftAck, checkDrift,
    refreshStatus, refreshMap, startSim, requestDownload, cancelDownload, confirmDownload, connect, disconnect,
    operate, clearMessage,
  };
}
