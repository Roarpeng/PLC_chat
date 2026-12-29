import { useMemo, useState } from "react";
import type { ExtendedNativeJob } from "./BlueprintDeliveryPanel";
import type { BlueprintProject } from "../state/stationWorkspace";
import { nonDriftBlockers, type RuntimeDebugController } from "../state/useRuntimeDebug";
import {
  describeAlarm,
  filterWatchRows,
  formatRuntimeValue,
  instanceAddressed,
  isInstanceOff,
  providersOf,
  sclExcerpt,
  stepSourceLines,
  summarizePlcSim,
  watchRows,
  type PlcSimAction,
  type RuntimeStationState,
} from "../state/runtimeDebug";

const KIND_LABELS: Record<string, string> = {
  step: "步序", timer: "计时", unit: "Unit 状态", command: "命令", status: "设备状态", port: "端口",
  signal: "IO 信号", host: "上位机", param: "参数", report: "协同", diag: "诊断", alarm: "报警", variable: "变量",
};

/** 监视表一次最多渲染的行数；更多时提示用过滤缩小范围。 */
const WATCH_ROW_LIMIT = 200;

export interface BlueprintRuntimePanelProps {
  project: BlueprintProject;
  /** 生成的 SCL（路径 → 文本）；诊断反查“蓝图步骤 → 块代码”时显示节选。 */
  scl?: Record<string, string>;
  jobs: ExtendedNativeJob[];
  runtime: RuntimeDebugController;
  onLocateStep: (station: string, step: number) => void;
  onLocateProvider: (provider: { reference: string; source: string; endpoint: string }) => void;
}

function clockOf(iso: string | undefined): string {
  if (!iso) return "";
  const time = iso.slice(11, 19);
  return time.length === 8 ? time : iso;
}

/** 下载确认框里的目标描述：让人看清这一次要写到哪台设备。 */
export function downloadTargetText(target: "plcsim" | "device", address: string, instance?: string | null): string {
  if (target === "plcsim") return `PLCSIM 仿真实例${instance ? `「${instance}」` : ""}`;
  return address.trim() ? `真机 PLC（${address.trim()}）` : "真机 PLC（地址未填）";
}

function StationCard({
  state,
  project,
  scl,
  runtime,
  onLocateStep,
  onLocateProvider,
}: {
  state: RuntimeStationState;
  project: BlueprintProject;
  scl: Record<string, string> | undefined;
  runtime: RuntimeDebugController;
  onLocateStep: (station: string, step: number) => void;
  onLocateProvider: (provider: { reference: string; source: string; endpoint: string }) => void;
}) {
  const [showCode, setShowCode] = useState(false);
  const [field, setField] = useState("");
  const number = state.step?.number;
  const providers = providersOf(state.blockedBy, runtime.map, project, state.id);
  const fault = state.fault === true || state.step?.state === 2;
  const hasAlarm = Boolean(state.alarmActive === true || state.resolvedAlarm?.active || fault);
  const alarmSummary = describeAlarm(state.firstAlarm, runtime.map, state.id, state.resolvedAlarm);
  const resolved = state.resolvedAlarm;
  // 诊断反查：当前步骤在生成的步序块里的位置。卡住时默认翻到“等待条件”那一段。
  const sources = stepSourceLines(runtime.map, state.id, number);
  const preferred = state.blocked ? "wait" : sources[0]?.field;
  const selected = sources.find((item) => item.field === (field || preferred)) || sources[0];
  const excerpt = selected ? sclExcerpt(scl, selected.file, selected.line) : null;
  return (
    <article className={`bp-runtime-station${fault ? " is-fault" : state.blocked ? " is-blocked" : ""}`} data-station={state.id}>
      <header>
        <div>
          <small>{state.id} · {state.unit}</small>
          <strong>{state.name}</strong>
        </div>
        <span className={`bp-pill ${fault ? "bp-pill--err" : state.blocked ? "bp-pill--warn" : "bp-pill--ok"}`}>
          {fault ? "故障" : state.blocked ? "阻塞等待" : state.unitState.name || "运行中"}
        </span>
      </header>
      <dl className="bp-runtime-kv">
        <dt>当前步</dt>
        <dd>
          {typeof number === "number" ? (
            <button type="button" className="bp-chip-btn" onClick={() => onLocateStep(state.id, number)}>
              步 {number} · {state.step.name || "—"} ↗
            </button>
          ) : (
            "—"
          )}
        </dd>
        <dt>模式 / 状态</dt>
        <dd>
          {state.mode.name || "—"} / {state.unitState.name || "—"}
          {state.previousState.name ? `（上一状态 ${state.previousState.name}）` : ""}
        </dd>
        <dt>步内时间</dt>
        <dd>{state.stepElapsedMs === null ? "—" : `${(state.stepElapsedMs / 1000).toFixed(1)} s`}</dd>
        <dt>Job</dt>
        <dd>{state.job === null ? "—" : String(state.job)}</dd>
        {hasAlarm && (
          <>
            <dt>故障定位</dt>
            <dd className="bp-runtime-alarm">
              <div>{alarmSummary || "存在故障"}</div>
              {resolved && (resolved.deviceId || resolved.physicalLocation) && (
                <div className="bp-muted">
                  {resolved.deviceId ? <>设备 <code>{resolved.deviceId}</code></> : null}
                  {resolved.physicalLocation ? ` · 物理位置：${resolved.physicalLocation}` : ""}
                  {typeof resolved.step === "number" ? (
                    <>
                      {" · "}
                      <button type="button" className="bp-chip-btn" onClick={() => onLocateStep(state.id, resolved.step as number)}>
                        定位步 {resolved.step} ↗
                      </button>
                    </>
                  ) : null}
                </div>
              )}
              {state.blockCode !== null && state.blockCode !== 0 ? (
                <div className="bp-muted">故障编码 {state.blockCode}</div>
              ) : null}
            </dd>
          </>
        )}
      </dl>

      {state.blocked && (
        <div className="bp-runtime-blocked" role="status">
          <strong>等待条件未满足，卡在这些变量：</strong>
          <ul>
            {state.blockedBy.map((entry, index) => (
              <li key={`${entry.variable || index}`}>
                <code>{entry.label || entry.variable || "未知变量"}</code>
                {entry.deviceId ? <span className="bp-badge">{entry.deviceId}</span> : null}
                {entry.location ? <span className="bp-muted">@{entry.location}</span> : null}
                <span>
                  = {entry.known ? formatRuntimeValue(entry.value) : "未知（未读到）"}
                  {entry.expected ? `（期望 ${entry.expected}）` : ""}
                </span>
              </li>
            ))}
          </ul>
          {providers.length > 0 && (
            <div className="bp-chip-row">
              {providers.map((provider, index) => (
                <button
                  key={`${provider.reference}:${index}`}
                  type="button"
                  className="bp-chip-btn"
                  onClick={() => onLocateProvider(provider)}
                >
                  追查 {provider.source} ({provider.endpoint}) ↗
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {!state.blocked && state.waitUnknown && (state.missingVariables || []).length > 0 && (
        <div className="bp-runtime-blocked" role="status">
          <strong>等待条件通信未知，以下变量尚未读到值：</strong>
          <ul>
            {(state.missingVariables || []).map((entry, index) => (
              <li key={`${entry.variable || index}`}>
                <code>{entry.label || entry.variable || "未知变量"}</code>
                {entry.deviceId ? <span className="bp-badge">{entry.deviceId}</span> : null}
                <span>= 未知（未读到）</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {sources.length > 0 && selected && (
        <div className="bp-runtime-code">
          <button type="button" className="bp-chip-btn" onClick={() => setShowCode((value) => !value)}>
            {showCode ? "收起生成代码" : "查看生成代码"} · {selected.file.split("/").pop()}
          </button>
          {showCode && (
            <>
              <div className="bp-chip-row">
                {sources.map((item) => (
                  <button
                    key={item.field}
                    type="button"
                    className={item.field === selected.field ? "bp-chip-btn is-active" : "bp-chip-btn"}
                    title={`${item.file}:${item.line}`}
                    onClick={() => setField(item.field)}
                  >
                    {item.label} · L{item.line}
                  </button>
                ))}
              </div>
              {excerpt ? (
                <pre className="bp-runtime-scl" data-file={excerpt.file}>
                  {excerpt.lines.map((line) => (
                    <div key={line.number} className={line.hit ? "is-hit" : ""}>
                      <span>{line.number}</span>
                      {line.text || " "}
                    </div>
                  ))}
                </pre>
              ) : (
                <p className="bp-muted">当前项目记录里没有这份生成代码（第 ④ 步生成后可查看）。</p>
              )}
              <p className="bp-muted">
                {selected.file} · 第 {selected.line} 行 · 由同一份蓝图 YAML 确定性生成
              </p>
            </>
          )}
        </div>
      )}

      <ol className="bp-runtime-steps">
        {state.steps.map((step) => (
          <li key={step.number} className={step.current ? "is-current" : ""}>
            <button type="button" onClick={() => onLocateStep(state.id, step.number)} title="在蓝图中定位此步骤">
              <span className="bp-runtime-steps__no">{step.number}</span>
              <span className="bp-runtime-steps__name">{step.name}</span>
              {step.waitSatisfied === null ? (
                <span className="bp-runtime-steps__wait is-unknown">?</span>
              ) : (
                <span className={`bp-runtime-steps__wait ${step.waitSatisfied ? "is-true" : "is-false"}`}>
                  {step.waitSatisfied ? "✓" : "✗"}
                </span>
              )}
            </button>
          </li>
        ))}
      </ol>
    </article>
  );
}

export function BlueprintRuntimePanel({
  project,
  scl,
  jobs,
  runtime,
  onLocateStep,
  onLocateProvider,
}: BlueprintRuntimePanelProps) {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const [target, setTarget] = useState<"plcsim" | "device">("plcsim");
  const [targetAddress, setTargetAddress] = useState("");
  const [pcInterface, setPcInterface] = useState("");
  const [endpoint, setEndpoint] = useState("");
  const [jobId, setJobId] = useState("");
  const [showDownloadDetail, setShowDownloadDetail] = useState(false);

  const downloadable = useMemo(() => jobs.filter((job) => job.state === "done"), [jobs]);
  const selectedJobId = downloadable.some((job) => job.job_id === jobId) ? jobId : downloadable[0]?.job_id || "";
  const selectedBuild=downloadable.find(job=>job.job_id===selectedJobId);
  const rows = useMemo(() => watchRows(runtime.map, runtime.snapshot), [runtime.map, runtime.snapshot]);
  const visible = useMemo(() => filterWatchRows(rows, query, kind), [rows, query, kind]);
  const kinds = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const row of rows) counts[row.kind] = (counts[row.kind] || 0) + 1;
    return Object.keys(counts).sort();
  }, [rows]);

  const sim = summarizePlcSim(runtime.plcsim);
  const held = runtime.plcsim?.ok ? runtime.plcsim.heldInstance : null;
  const sessionOk = runtime.bridge?.session?.ok !== false && runtime.bridge !== null;
  const stations = runtime.snapshot?.ok ? runtime.snapshot.stations || [] : [];
  const notes = (runtime.plcsim?.notes || []).filter(Boolean);
  const pending = runtime.pendingDownload;
  const confirmJob = downloadable.find((job) => job.job_id === pending?.jobId);
  const activeDrift = pending?.drift ?? runtime.drift;
  const hardBlockers = nonDriftBlockers(pending?.review);
  const addressNeeded = target === "device" && !targetAddress.trim();
  const driftBlocked = Boolean(
    pending?.target === "device" && activeDrift?.requires_force_confirm && !runtime.driftAck,
  );
  const canIssueTicketOnConfirm = Boolean(
    pending?.target === "device" &&
      hardBlockers.length === 0 &&
      activeDrift?.requires_force_confirm &&
      runtime.driftAck,
  );
  const missingTicket = Boolean(pending?.review && !pending.review.ticket && !canIssueTicketOnConfirm);
  // 实例下载前没有 IP 地址（0.0.0.0），关机（Off）的实例也连不上：这时默认端点无处可连，除非手填了端点（真机）。
  const addressed = instanceAddressed(held);
  const customEndpoint = endpoint.trim();
  const canConnect = customEndpoint !== "" || addressed;
  const working = runtime.working !== "";

  const operate = (action: PlcSimAction) => void runtime.operate(action);

  const resolvedDriftEndpoint =
    endpoint.trim() || (targetAddress.trim() ? `opc.tcp://${targetAddress.trim()}:4840` : "");

  const requestDownload = () =>
    runtime.requestDownload(
      target === "device"
        ? {
            jobId: selectedJobId,
            target,
            targetAddress,
            pcInterface: pcInterface.trim(),
            driftEndpoint: resolvedDriftEndpoint,
          }
        : { jobId: selectedJobId, target, instanceName: held?.name },
    );

  return (
    <section className="bp-runtime" aria-label="步骤 5：调试运行面板" data-connected={runtime.connected ? "true" : "false"}>
      <div className="bp-card">
        <div className="bp-card__header">
          <div>
            <span className="bp-eyebrow">STEP 5 · 调试运行（PLCSIM + OPC UA 只读监控）</span>
            <h2>下载 → 运行 → 监视</h2>
            <p className="bp-muted">
              左侧蓝图实时点亮当前步、标出故障与阻塞；下表是全部监控变量。监控只读——这里没有写变量的入口，
              序列的触发请在 TIA 在线监控表或 PLCSIM 序列里给入信号。
            </p>
          </div>
          <div className="bp-card__actions">
            <span className={`bp-pill ${runtime.bridge === null ? "bp-pill--muted" : sessionOk ? "bp-pill--ok" : "bp-pill--err"}`}>
              {runtime.bridge === null ? "桥接连接中…" : sessionOk ? "桥接已连接" : "桥接未连接"}
            </span>
            <span className={`bp-pill ${sim.tone === "ok" ? "bp-pill--ok" : sim.tone === "warn" ? "bp-pill--err" : "bp-pill--muted"}`}>
              {sim.label}
            </span>
            <span className={`bp-pill ${runtime.connected ? "bp-pill--accent" : "bp-pill--muted"}`}>
              {runtime.connected ? `监控中 · ${runtime.snapshot?.session?.variables ?? 0} 变量` : "监控未连接"}
            </span>
          </div>
        </div>

        {notes.length > 0 && (
          <div className="bp-runtime-notes" role="alert">
            <strong>环境提示</strong>
            <ul>
              {notes.map((note, index) => (
                <li key={index}>{note}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="bp-runtime-flow">
          <div className="bp-runtime-step">
            <small>① 仿真器</small>
            <p className={sim.tone === "ok" ? "" : "bp-muted"}>{sim.text}</p>
            <button type="button" disabled={working || sim.tone === "ok"} onClick={() => void runtime.startSim()}>
              {runtime.working === "start" ? "启动中…" : sim.tone === "ok" ? "实例已启动" : "启动仿真实例"}
            </button>
          </div>

          <div className="bp-runtime-step">
            <small>② 下载（会改写 PLC，需确认）</small>
            {downloadable.length === 0 ? (
              <p className="bp-muted">还没有可下载的博途工程，请先在第 ④ 步生成。</p>
            ) : (
              <label className="bp-field">
                <span>选择一次原生构建</span>
                <select value={selectedJobId} disabled={working || pending !== null} onChange={(e) => setJobId(e.target.value)}>
                  {downloadable.map((job) => (
                    <option key={job.job_id} value={job.job_id}>
                      {job.version_label || job.spec_hash.slice(0, 12)} · {job.job_id.slice(0, 8)}
                      {job.is_historical ? " · 历史" : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="bp-field">
              <span>下载目标</span>
              <select value={target} disabled={working || pending !== null} onChange={(e) => setTarget(e.target.value as "plcsim" | "device")}>
                <option value="plcsim">PLCSIM 仿真实例</option>
                <option value="device">真机 PLC</option>
              </select>
            </label>
            {target === "device" && (
              <>
                <label className="bp-field">
                  <span>PLC 地址（IP）</span>
                  <input value={targetAddress} disabled={working||!!pending} placeholder="请填写已审查的地址" onChange={(e) => setTargetAddress(e.target.value)} />
                </label>
                <label className="bp-field">
                  <span>本机网卡名（可选，多网卡时填）</span>
                  <input value={pcInterface} disabled={working||!!pending} placeholder="留空自动选择" onChange={(e) => setPcInterface(e.target.value)} />
                </label>
                <button
                  type="button"
                  disabled={working || pending !== null || !selectedJobId}
                  onClick={() => void runtime.checkDrift({ jobId: selectedJobId, endpoint: resolvedDriftEndpoint })}
                >
                  {runtime.working === "drift_check" ? "正在核对漂移…" : "核对真机程序漂移"}
                </button>
              </>
            )}
            <button
              type="button"
              className="bp-primary"
              disabled={working || pending !== null || !selectedJobId}
              onClick={requestDownload}
            >
              {runtime.working==="preflight"?"正在核对…":"检查交付条件（不下载）"}
            </button>
          </div>

          <div className="bp-runtime-step">
            <small>③ 连接监控（只读）</small>
            <p>{selectedBuild?.monitor_map_sha256?"核对构建 "+selectedBuild.job_id.slice(0,12)+" 的运行标识与心跳":"没有可核验的构建映射。连接后仅显示原始变量，实时步骤保持关闭。"}</p>
            {runtime.snapshot?.verification&&<p role="status">{runtime.snapshot.verification.reason} · {runtime.snapshot.verification.build?.spec_hash?.slice(0,12)}</p>}
            <p className={runtime.connected ? "" : "bp-muted"}>
              {runtime.connected
                ? `${runtime.snapshot?.session?.endpoint || ""} · ${runtime.snapshot?.session?.mode || ""}`
                : runtime.snapshot?.session?.lastError
                  ? `会话断开：${runtime.snapshot.session.lastError}`
                  : runtime.mapError
                    ? `监控映射表不可用：${runtime.mapError}`
                    : !held
                      ? `映射表 ${runtime.map ? Object.keys(runtime.map.variables).length : 0} 个变量；启动仿真实例并下载后连接，真机在下方填端点`
                      : !addressed && !customEndpoint
                        ? "实例尚未上电或尚未下载，还没有 IP 地址——先在 ① 上电、② 下载，或在下方填写端点连接真机"
                        : `映射表 ${runtime.map ? Object.keys(runtime.map.variables).length : 0} 个变量`}
            </p>
            {runtime.connected ? (
              <button type="button" disabled={working} onClick={() => void runtime.disconnect()}>
                断开监控
              </button>
            ) : (
              <>
                <label className="bp-field">
                  <span>OPC UA 端点（可选）</span>
                  <input
                    value={endpoint}
                    disabled={working}
                    placeholder="留空＝仿真实例地址；真机填 opc.tcp://IP:4840"
                    aria-label="OPC UA 端点"
                    onChange={(e) => setEndpoint(e.target.value)}
                  />
                </label>
                <button type="button" disabled={working || !canConnect} onClick={() => void runtime.connect(endpoint,selectedBuild?.monitor_map_sha256?selectedJobId:"")}>
                  {runtime.working === "connect" ? "连接中…" : "连接 OPC UA"}
                </button>
              </>
            )}
            {held && !isInstanceOff(held) && (
              <span className="bp-inline-row">
                <button type="button" disabled={working} onClick={() => operate("run")} title="把仿真实例的 CPU 切到 RUN">
                  RUN
                </button>
                <button type="button" disabled={working} onClick={() => operate("stop")} title="把仿真实例的 CPU 切到 STOP">
                  STOP
                </button>
                <button type="button" disabled={working} onClick={() => operate("powerOff")} title="关闭仿真实例（监控会话随之断开；下次下载会重新启动）">
                  关机
                </button>
              </span>
            )}
          </div>
        </div>

        {target === "device" && activeDrift && !pending && (
          <div className="bp-runtime-notes" role="status" aria-label="真机程序漂移核对结果">
            <div className="bp-split-line">
              <strong>
                现场程序漂移核对 ·{" "}
                {activeDrift.status === "clean"
                  ? "clean（指纹一致）"
                  : activeDrift.status === "drifted"
                    ? "drifted（检测到漂移）"
                    : activeDrift.status === "unmanaged_plc"
                      ? "unmanaged_plc（无构建标识）"
                      : `unreachable（无法连接）`}
              </strong>
              <span
                className={`bp-pill ${
                  activeDrift.status === "clean"
                    ? "bp-pill--ok"
                    : activeDrift.status === "unreachable"
                      ? "bp-pill--muted"
                      : "bp-pill--warn"
                }`}
              >
                {activeDrift.status}
              </span>
            </div>
            <p>{activeDrift.summary}</p>
            {(activeDrift.expected_identity || activeDrift.live_identity) && (
              <p className="bp-muted">
                预期指纹：<code>{activeDrift.expected_identity || "—"}</code> · 现场指纹：
                <code>{activeDrift.live_identity || "—"}</code>
              </p>
            )}
            {activeDrift.changed_blocks.length > 0 && (
              <p className="bp-muted">
                差异程序块：<code>{activeDrift.changed_blocks.join("、")}</code>
              </p>
            )}
            {activeDrift.extra_live_blocks.length > 0 && (
              <p className="bp-muted">
                现场多出程序块：<code>{activeDrift.extra_live_blocks.join("、")}</code>
              </p>
            )}
            {activeDrift.missing_live_blocks.length > 0 && (
              <p className="bp-muted">
                现场缺失程序块：<code>{activeDrift.missing_live_blocks.join("、")}</code>
              </p>
            )}
            {activeDrift.status === "unreachable" && activeDrift.error && (
              <p className="bp-muted">连接明细：{activeDrift.error}</p>
            )}
          </div>
        )}

        {hardBlockers.length ? (
          <section className="bp-card" aria-label="交付检查结果">
            <strong>未满足交付条件 · 没有执行下载</strong>
            <p>{pending!.target==="device"?"真机":"仿真"} · 版本 {pending!.review!.spec_hash.slice(0,12)} · 构建 {pending!.jobId.slice(0,12)}</p>
            <ul>{hardBlockers.map(x=><li key={x}>{x}</li>)}</ul>
            {pending!.review!.unbound.length>0&&<details><summary>待绑信号 · {pending!.review!.unbound.length}</summary>{pending!.review!.unbound.join("、")}</details>}
            {pending!.review!.notices.map(x=><small key={x}>{x}</small>)}
            <button onClick={runtime.cancelDownload}>关闭检查结果</button>
          </section>
        ) : pending && (
          <div className="bp-runtime-confirm" role="dialog" aria-label="确认下载">
            <div>
              <strong>确认下载？</strong>
              {pending.review&&<>
                <p>版本 {pending.review.spec_hash.slice(0,12)} · 源码 {pending.review.source.slice(0,12)} · 归档 {pending.review.archive.slice(0,12)}</p>
                <p>范围 {pending.review.digest.slice(0,16)} · 5 分钟内单次有效</p>
                {pending.review.notices.map(x=><p key={x}>{x}</p>)}
              </>}
              <p>
                将把构建 <code>{confirmJob?.job_id.slice(0, 12) || pending.jobId.slice(0, 12)}</code>
                {confirmJob?.version_label ? `（${confirmJob.version_label}）` : ""} 的程序与硬件组态写入{" "}
                <b>{downloadTargetText(pending.target, pending.targetAddress || "", pending.instanceName||held?.name)}</b>，目标上原有的程序会被覆盖。
              </p>
              {pending.target === "device" && activeDrift && (
                <div className="bp-craft-warn" role="status" aria-label="下载前真机漂移摘要" style={{ marginTop: 8, marginBottom: 8 }}>
                  <strong>
                    现场漂移状态：<code>{activeDrift.status}</code>
                  </strong>
                  <p style={{ margin: "4px 0" }}>{activeDrift.summary}</p>
                  {(activeDrift.expected_identity || activeDrift.live_identity) && (
                    <p className="bp-muted" style={{ margin: "2px 0" }}>
                      预期指纹 <code>{activeDrift.expected_identity || "—"}</code> · 现场指纹{" "}
                      <code>{activeDrift.live_identity || "—"}</code>
                    </p>
                  )}
                  {activeDrift.changed_blocks.length > 0 && (
                    <p className="bp-muted" style={{ margin: "2px 0" }}>
                      变更程序块：<code>{activeDrift.changed_blocks.join("、")}</code>
                    </p>
                  )}
                  {activeDrift.requires_force_confirm && (
                    <label className="bp-toggle-inline" style={{ marginTop: 6 }}>
                      <input
                        type="checkbox"
                        checked={runtime.driftAck}
                        onChange={(e) => runtime.setDriftAck(e.target.checked)}
                      />
                      <span>我已核对现场程序漂移与差异，确认覆盖下载</span>
                    </label>
                  )}
                </div>
              )}
              <p className="bp-muted">目标设备上的“信任/允许”弹窗仍需你在 PLCSIM 或 TIA Portal 里亲自确认。</p>
            </div>
            <div className="bp-card__actions">
              <button type="button" className="bp-primary" disabled={working||missingTicket||(pending.review&&pending.review.spec_hash!==confirmJob?.spec_hash)||addressNeeded||driftBlocked||(pending.target==="plcsim"&&held?.name!==pending.instanceName)} onClick={() => void runtime.confirmDownload()}>
                确认下载
              </button>
              <button type="button" disabled={working} onClick={runtime.cancelDownload}>
                取消
              </button>
            </div>
          </div>
        )}

        {runtime.notice && (
          <div className="bp-notice" role="status">
            <span>{runtime.notice}</span>
            <button type="button" onClick={runtime.clearMessage} aria-label="关闭提示">
              ×
            </button>
          </div>
        )}
        {runtime.error && (
          <div className="bp-error" role="alert">
            <div className="bp-error__main">
              <span>{runtime.error}</span>
              <button type="button" onClick={runtime.clearMessage} aria-label="关闭错误">
                ×
              </button>
            </div>
          </div>
        )}

        {runtime.lastDownload && (
          <div className={`bp-runtime-result ${runtime.lastDownload.ok ? "is-ok" : "is-fail"}`}>
            <button type="button" className="bp-chip-btn" onClick={() => setShowDownloadDetail((value) => !value)}>
              {showDownloadDetail ? "收起" : "查看"}上次下载详情（{runtime.lastDownload.ok ? "成功" : "失败"}
              {runtime.lastDownload.download?.elapsedSeconds !== undefined ? ` · ${runtime.lastDownload.download.elapsedSeconds.toFixed(1)} s` : ""}）
            </button>
            {runtime.lastDownload.opcUaEndpoint && <span className="bp-mono">OPC UA：{runtime.lastDownload.opcUaEndpoint}</span>}
            {showDownloadDetail && (
              <div className="bp-runtime-log">
                {(runtime.lastDownload.download?.messages || []).map((message, index) => (
                  <div key={index} className={`bp-runtime-log__line is-${message.state || "info"}`}>
                    <span>{message.state || "info"}</span>
                    {message.text}
                  </div>
                ))}
                {(Array.isArray(runtime.lastDownload.download?.errors)
                  ? runtime.lastDownload.download?.errors
                  : typeof runtime.lastDownload.download?.errors === "number" && runtime.lastDownload.download.errors > 0
                    ? [`编译/下载错误总数：${runtime.lastDownload.download.errors}`]
                    : []
                ).map((text, index) => (
                  <div key={`e${index}`} className="bp-runtime-log__line is-error">
                    <span>error</span>
                    {text}
                  </div>
                ))}
                {(Array.isArray(runtime.lastDownload.download?.warnings)
                  ? runtime.lastDownload.download?.warnings
                  : typeof runtime.lastDownload.download?.warnings === "number" && runtime.lastDownload.download.warnings > 0
                    ? [`警告总数：${runtime.lastDownload.download.warnings}`]
                    : []
                ).map((text, index) => (
                  <div key={`w${index}`} className="bp-runtime-log__line is-warning">
                    <span>warning</span>
                    {text}
                  </div>
                ))}
                {(runtime.lastDownload.plcSimInstance?.ips || []).length > 0 && (
                  <div className="bp-runtime-log__line">
                    <span>instance</span>
                    仿真实例 {runtime.lastDownload.plcSimInstance?.name} · {(runtime.lastDownload.plcSimInstance?.ips || []).join(", ")}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {runtime.snapshot?.timeline?.length ? <details className="bp-card">
        <summary>观测时间线 · 最近 {runtime.snapshot.timeline.length} 条变化</summary>
        <p>仅列出采样时观察到的变化。采样间隙内的先后顺序未知。</p>
        <ol>{runtime.snapshot.timeline.slice().reverse().map((entry,i)=><li key={i}>
          <code>{clockOf(entry.at)}</code>　{entry.summary}
        </li>)}</ol>
      </details>:null}
      <div className="bp-runtime-grid">
        <div className="bp-card">
          <div className="bp-card__header">
            <div>
              <span className="bp-eyebrow">变量监视表 · 只读</span>
              <h3>
                {visible.length} / {rows.length} 变量
                {runtime.snapshot?.at ? <small className="bp-muted"> · 刷新于 {clockOf(runtime.snapshot.at)}</small> : null}
              </h3>
            </div>
            <input
              type="search"
              value={query}
              placeholder="过滤：DB / 变量 / 标签 / 工站"
              aria-label="过滤监控变量"
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <div className="bp-chip-row bp-runtime-kinds">
            <button type="button" className={kind === "" ? "bp-chip-btn is-active" : "bp-chip-btn"} onClick={() => setKind("")}>
              全部 {rows.length}
            </button>
            {kinds.map((item) => (
              <button
                key={item}
                type="button"
                className={kind === item ? "bp-chip-btn is-active" : "bp-chip-btn"}
                onClick={() => setKind(kind === item ? "" : item)}
              >
                {KIND_LABELS[item] || item}
              </button>
            ))}
          </div>
          {rows.length === 0 ? (
            <p className="bp-muted">
              {runtime.connected ? "映射表为空：这个项目还没有可监控的生成结果。" : "连接监控后这里按秒刷新全部监控变量。"}
            </p>
          ) : (
            <div className="bp-table-wrap bp-runtime-table">
              <table className="bp-data-table">
                <thead>
                  <tr>
                    <th>变量</th>
                    <th>标签 / 设备位置</th>
                    <th>类型</th>
                    <th>值</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.slice(0, WATCH_ROW_LIMIT).map((row) => (
                    <tr key={row.node} className={row.known ? "" : "is-unknown"} title={`${row.station} · ${row.kind}`}>
                      <td className="bp-mono">
                        {row.db}.{row.path}
                      </td>
                      <td>
                        <div>{row.label}</div>
                        {(row.deviceId || row.location) && (
                          <small className="bp-muted">
                            {row.deviceId ? <code>{row.deviceId}</code> : null}
                            {row.deviceId && row.location ? " @ " : ""}
                            {row.location}
                          </small>
                        )}
                      </td>
                      <td className="bp-mono">{row.type}</td>
                      <td className={`bp-runtime-value${row.known ? "" : " is-unknown"}`}>{formatRuntimeValue(row.value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {visible.length > WATCH_ROW_LIMIT && (
                <p className="bp-muted bp-runtime-more">只显示前 {WATCH_ROW_LIMIT} 条，另有 {visible.length - WATCH_ROW_LIMIT} 条，请用过滤缩小范围。</p>
              )}
            </div>
          )}
        </div>

        <div className="bp-card">
          <div className="bp-card__header">
            <div>
              <span className="bp-eyebrow">工站状态 · 蓝图元素 ↔ 运行时</span>
              <h3>{stations.length ? `${stations.length} 个工站` : "未连接"}</h3>
            </div>
          </div>
          {stations.length === 0 ? (
            <p className="bp-muted">连接监控后，这里显示每个工站的当前步、等待条件，以及卡住时是哪几个变量没满足。</p>
          ) : (
            <div className="bp-runtime-stations">
              {stations.map((state) => (
                <StationCard
                  key={state.id}
                  state={state}
                  project={project}
                  scl={scl}
                  runtime={runtime}
                  onLocateStep={onLocateStep}
                  onLocateProvider={onLocateProvider}
                />
              ))}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
