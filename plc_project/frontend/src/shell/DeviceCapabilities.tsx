import { useEffect, useState } from "react";
import { blueprintApi, type BlueprintProject, type BlueprintRecord } from "../state/stationWorkspace";

type Part = {
  station: string;
  name: string;
  id: string;
  driver: string;
  label: string;
  location: string;
  reserved: boolean;
  array?: boolean;
  uses?: {
    ref: string;
    kind: string;
    field: string;
    step: number | null;
    label: string;
    wait: string | null;
    timeout_ms: number | null;
  }[];
  commands: Record<string, { params: Record<string, string>; outputs: string[]; pulses: string[] }>;
  feedback: Record<string, string>;
  io: { pin: string; signal: string; address: string | null; kind: string }[];
};

export type SamplingAuditRow = {
  station: string;
  name: string;
  step?: number;
  kind?: string;
  device?: string;
  driver?: string;
  channels?: string[];
  unbound?: string[];
  faults?: string[];
  legacy?: boolean;
  thresholds?: Record<string, unknown>;
  checks?: { label: string; condition?: string; passed?: boolean; detail?: string }[];
  warning?: string;
  warnings?: string[];
  message?: string;
};

type Report = {
  spec_hash: string;
  capabilities: Part[];
  sampling: SamplingAuditRow[];
};

export function collectAnalogThresholdChecks(
  projectData: BlueprintProject | undefined,
  sampling: SamplingAuditRow[],
): { station: string; name: string; device: string; driver: string; rules: string[]; unbound: string[] }[] {
  const fromSampling = new Set(
    sampling.filter((r) => r.driver === "analog_in" || r.driver === "battery_mon" || r.thresholds || r.checks?.length).map(
      (r) => `${r.station}:${r.device || ""}`,
    ),
  );
  const out: { station: string; name: string; device: string; driver: string; rules: string[]; unbound: string[] }[] = [];
  for (const st of projectData?.stations || []) {
    if (st.reserved) continue;
    for (const [devKey, dev] of Object.entries(st.devices || {})) {
      if (dev.driver !== "analog_in" && dev.driver !== "battery_mon") continue;
      if (fromSampling.has(`${st.station}:${devKey}`)) continue;
      const rules: string[] = [];
      for (const step of st.steps) {
        for (const h of step.when || []) {
          if (h.if.includes(devKey + ".") && /[<>]=?|=/.test(h.if)) {
            rules.push(`第 ${step.step} 步分支: ${h.if}`);
          }
        }
        if (step.wait && step.wait.includes(devKey + ".") && /[<>]=?|=/.test(step.wait)) {
          rules.push(`第 ${step.step} 步等待: ${step.wait}`);
        }
      }
      for (const g of st.guards || []) {
        if (g.if.includes(devKey + ".") && /[<>]=?|=/.test(g.if)) {
          rules.push(`常驻监视: ${g.if}`);
        }
      }
      const ioRows = Array.isArray(dev.io) ? dev.io : [dev.io || {}];
      const unbound: string[] = [];
      for (const row of ioRows) {
        for (const sigKey of Object.values(row)) {
          if (!sigKey || sigKey.startsWith("@")) continue;
          const sig = projectData?.signals?.[sigKey];
          if (sig && !sig.address?.trim()) unbound.push(sigKey);
        }
      }
      out.push({
        station: st.station,
        name: st.name || st.station,
        device: dev.label || devKey,
        driver: dev.driver,
        rules,
        unbound,
      });
    }
  }
  return out;
}

export function DeviceCapabilities({
  project,
  upgrade,
  locate,
  onResource,
}: {
  project: BlueprintRecord;
  upgrade?: () => void;
  onResource?: (sid: string) => void;
  locate: (station: string, n: number) => void;
}) {
  const [data, set] = useState<Report>();
  const [error, fail] = useState("");
  const [sid, select] = useState("");

  useEffect(() => {
    let active = true;
    blueprintApi<Report>(project.project_id, "/methods/review", "POST", { spec_hash: project.spec_hash })
      .then((d) => {
        if (active) {
          set(d);
          const firstCapStation = d.capabilities[0]?.station;
          const firstProjectStation = project.project?.stations?.[0]?.station;
          select(firstCapStation || firstProjectStation || "");
        }
      })
      .catch((e) => {
        if (active) fail(e.message);
      });
    return () => {
      active = false;
    };
  }, [project.project_id, project.spec_hash]);

  if (!data) return <p role="status">{error || "读取已保存的驱动声明…"}</p>;

  const stations = new Map<string, string>();
  for (const st of project.project?.stations || []) {
    stations.set(st.station, `${st.name || st.station}${st.role === "process" ? "（调度/端口）" : st.reserved ? "（预留）" : ""}`);
  }
  for (const d of data.capabilities) {
    if (!stations.has(d.station)) stations.set(d.station, d.name);
  }

  const stationCaps = data.capabilities.filter((d) => d.station === sid);
  const selectedStation = project.project?.stations?.find((s) => s.station === sid);
  const analogChecks = collectAnalogThresholdChecks(project.project, data.sampling);
  const linksMap = project.project?.links || {};

  return (
    <section className="bp-delivery">
      <h2>设备能力 · {data.spec_hash.slice(0, 12)}</h2>
      <p>按当前规格解析驱动声明与端口契约。命令、参数和布尔反馈可用于工艺校验，实际接线来自各自的实例。</p>
      {(data.sampling.length > 0 || analogChecks.length > 0) && (
        <section className="bp-card" aria-label="采集与模拟量阈值检查">
          <h3>采集、模拟量阈值与数据有效性</h3>
          {data.sampling.map((row, idx) => {
            const channels = row.channels || [];
            const unbound = row.unbound || [];
            const faults = row.faults || [];
            const warnings = row.warnings || (row.warning ? [row.warning] : []);
            return (
              <div key={`${row.station}:${row.step ?? row.device ?? idx}`} style={{ marginBottom: 8 }}>
                {row.step != null ? (
                  <button type="button" onClick={() => locate(row.station, row.step!)}>
                    {row.name} · 第 {row.step} 步 ↗
                  </button>
                ) : (
                  <strong>
                    {row.name}
                    {row.device ? ` · ${row.device}` : ""}
                    {row.driver ? ` (${row.driver})` : ""}
                  </strong>
                )}
                <p>
                  {channels.length} 个采集通道 · {unbound.length} 个待绑定 ·{" "}
                  {row.legacy ? "旧版完成标志未校验数据有效性" : row.message || "已分开记录窗口结束和数据有效性"}
                </p>
                {row.thresholds && Object.keys(row.thresholds).length > 0 && (
                  <p>
                    阈值核查：
                    {Object.entries(row.thresholds)
                      .map(([k, v]) => `${k}=${String(v)}`)
                      .join(" · ")}
                  </p>
                )}
                {row.checks && row.checks.length > 0 && (
                  <ul>
                    {row.checks.map((c, ci) => (
                      <li key={ci}>
                        {c.label}
                        {c.condition ? ` (${c.condition})` : ""}
                        {c.passed === false ? " · 未满足" : c.passed === true ? " · 通过" : ""}
                        {c.detail ? ` — ${c.detail}` : ""}
                      </li>
                    ))}
                  </ul>
                )}
                {!!unbound.length && <p className="da-warn">待绑 · {unbound.join("、")}</p>}
                {warnings.map((w, wi) => (
                  <p key={wi} className="da-warn">
                    模拟量提醒 · {w}
                  </p>
                ))}
                <p>关联驱动故障 · {faults.join("、") || "未声明"}</p>
              </div>
            );
          })}
          {analogChecks.map((item) => (
            <div key={`${item.station}:${item.device}`} style={{ marginBottom: 8 }}>
              <strong>
                {item.name} · {item.device} ({item.driver})
              </strong>
              <p>
                阈值保护：{item.rules.length ? item.rules.join("；") : "尚未在步骤或常驻监视中声明数值阈值比较"}
              </p>
              {item.unbound.length > 0 && <p className="da-warn">模拟量通道待绑 · {item.unbound.join("、")}</p>}
            </div>
          ))}
          {data.sampling.some((x) => x.legacy) && (
            <button type="button" disabled={!upgrade} onClick={upgrade}>
              预览采集有效性升级
            </button>
          )}
          <small>任务结束只表示动作流程完成。模拟输入齐全不代表现场接线完整，也不能判定产品测试合格。</small>
        </section>
      )}
      {!stations.size ? (
        <p>当前版本暂无可展示的工站或端口声明。</p>
      ) : (
        <label>
          工站实例{" "}
          <select aria-label="工站实例" value={sid} onChange={(e) => select(e.target.value)}>
            {[...stations].map(([id, name]) => (
              <option key={id} value={id}>
                {name} · {id}
              </option>
            ))}
          </select>
        </label>
      )}
      {onResource &&
        sid &&
        data.capabilities.some(
          (d) => d.station === sid && !d.reserved && Object.values(d.feedback).includes("Bool"),
        ) && (
          <button type="button" onClick={() => onResource(sid)}>
            用本工站分析共享资源
          </button>
        )}
      {stationCaps.length === 0 && selectedStation && (
        <section className="bp-card" aria-label="纯端口与流程工站契约">
          <h3>
            {selectedStation.name}（{selectedStation.station}）·{" "}
            {selectedStation.role === "process" ? "调度节点" : "纯端口流程工站"}
          </h3>
          <p>
            本工站未绑定物理驱动元件，通过站间端口与步序协同完成调度（共 {selectedStation.steps.length} 步）。
          </p>
          {Object.keys(selectedStation.ports || {}).length > 0 ? (
            <div className="bp-table-wrap">
              <table className="bp-data-table">
                <thead>
                  <tr>
                    <th>端口名</th>
                    <th>方向</th>
                    <th>类型</th>
                    <th>说明</th>
                    <th>关联连线</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(selectedStation.ports || {}).map(([portName, port]) => {
                    const endpoint = `${selectedStation.station}.${portName}`;
                    const linked = Object.entries(linksMap)
                      .filter(([, lk]) => lk.source === endpoint || lk.target === endpoint)
                      .map(([lid, lk]) => `${lid}: ${lk.source} → ${lk.target}`);
                    return (
                      <tr key={portName}>
                        <td>
                          <code>Port.{portName}</code>
                        </td>
                        <td>{port.direction === "out" ? "输出 (out)" : "输入 (in)"}</td>
                        <td>{port.type}</td>
                        <td>{port.label || "—"}</td>
                        <td>{linked.join("；") || "未连线"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="bp-muted">该工站暂未声明输入/输出端口。</p>
          )}
          {selectedStation.steps.length > 0 && (
            <button type="button" onClick={() => locate(selectedStation.station, selectedStation.initial_step ?? selectedStation.steps[0].step)}>
              定位到工站步序 ↗
            </button>
          )}
        </section>
      )}
      {stationCaps.map((d, i) => (
        <details key={sid + i} className="bp-card" open={i === 0}>
          <summary>
            <strong>
              {d.label} · {d.id || "未编号"}
            </strong>
            {" · "}
            {Object.keys(d.commands).length} 个动作 · {Object.keys(d.feedback).length} 项反馈
            {d.reserved ? " · 预留" : ""}
          </summary>
          <p>
            {d.location} · <code>{d.driver}</code>
          </p>
          {d.uses && d.uses.length > 0 && (
            <details>
              <summary>动作与反馈引用 · {d.uses.length} 处</summary>
              {d.array && <p>此处列出数组的引用，具体元素以运行下标为准。</p>}
              {d.uses.map((u, n) => (
                <p key={n}>
                  {u.step != null ? (
                    <button type="button" onClick={() => locate(d.station, u.step!)}>
                      第 {u.step} 步 · {u.label} ↗
                    </button>
                  ) : (
                    u.label
                  )}
                  　{u.kind === "command" ? "动作" : "反馈"} · {u.ref}
                  {u.kind === "command" && u.wait && <code>　等待 {u.wait}</code>}
                  {u.timeout_ms != null && <small>　超时 {u.timeout_ms} ms</small>}
                </p>
              ))}
            </details>
          )}
          {Object.entries(d.commands).map(([name, c]) => (
            <p key={name}>
              <code>
                {name}(
                {Object.entries(c.params)
                  .map(([key, typ]) => key + " " + typ)
                  .join(", ")}
                )
              </code>
              　写入 {c.outputs.join("、")}
              {c.pulses.length ? " · 脉冲 " + c.pulses.join("、") : ""}
            </p>
          ))}
          <p>
            反馈　
            {Object.entries(d.feedback)
              .map(([k, t]) => k + " " + t)
              .join("、") || "未声明"}
          </p>
          <div className="bp-table-wrap">
            <table className="bp-data-table">
              <thead>
                <tr>
                  <th>引脚</th>
                  <th>信号</th>
                  <th>地址或来源</th>
                </tr>
              </thead>
              <tbody>
                {d.io.map((x) => {
                  const isContract = x.address?.startsWith("@") || x.signal?.startsWith("@");
                  return (
                    <tr key={x.pin}>
                      <td>{x.pin}</td>
                      <td>{x.signal}</td>
                      <td>
                        {isContract
                          ? `报文块契约 (${x.address || x.signal})`
                          : x.kind === "interface"
                            ? "通信接口"
                            : x.address || "待绑定"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </details>
      ))}
    </section>
  );
}
