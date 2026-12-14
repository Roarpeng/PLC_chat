import { useEffect, useState } from "react";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";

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
type Report = {
  spec_hash: string;
  capabilities: Part[];
  sampling: {
    station: string;
    name: string;
    step: number;
    channels: string[];
    unbound: string[];
    faults: string[];
    legacy: boolean;
  }[];
};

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
  const [data, set] = useState<Report>(),
    [error, fail] = useState(""),
    [sid, select] = useState("");
  useEffect(() => {
    let active = true;
    blueprintApi<Report>(project.project_id, "/methods/review", "POST", { spec_hash: project.spec_hash })
      .then((d) => {
        if (active) {
          set(d);
          select(d.capabilities[0]?.station || "");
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
  const stations = new Map(data.capabilities.map((d) => [d.station, d.name]));
  return (
    <section className="bp-delivery">
      <h2>设备能力 · {data.spec_hash.slice(0, 12)}</h2>
      <p>按当前规格解析驱动声明。命令、参数和布尔反馈可用于工艺校验，实际接线来自各自的实例。</p>
      {!!data.sampling.length && (
        <section className="bp-card">
          <h3>采集与数据有效性</h3>
          {data.sampling.map((row) => (
            <div key={row.station + row.step}>
              <button onClick={() => locate(row.station, row.step)}>
                {row.name} · 第 {row.step} 步 ↗
              </button>
              <p>
                {row.channels.length} 个采集通道 · {row.unbound.length} 个待绑定 ·{" "}
                {row.legacy ? "旧版完成标志未校验数据有效性" : "已分开记录窗口结束和数据有效性"}
              </p>
              {!!row.unbound.length && <p className="da-warn">待绑 · {row.unbound.join("、")}</p>}
              <p>关联驱动故障 · {row.faults.join("、") || "未声明"}</p>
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
        <p>此规格仅含流程和端口，未声明元器件。</p>
      ) : (
        <label>
          工站实例{" "}
          <select value={sid} onChange={(e) => select(e.target.value)}>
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
      {data.capabilities
        .filter((d) => d.station === sid)
        .map((d, i) => (
          <details key={sid + i} className="bp-card" open={i === 0}>
            <summary>
              <strong>
                {d.label} · {d.id || "未编号"}
              </strong>
              {" · "}{Object.keys(d.commands).length} 个动作 · {Object.keys(d.feedback).length} 项反馈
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
                  {d.io.map((x) => (
                    <tr key={x.pin}>
                      <td>{x.pin}</td>
                      <td>{x.signal}</td>
                      <td>{x.kind === "interface" ? "通信接口" : x.address || "待绑定"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        ))}
    </section>
  );
}
