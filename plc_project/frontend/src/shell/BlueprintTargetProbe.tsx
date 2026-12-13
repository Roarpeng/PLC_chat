import { useState } from "react";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";

type Trace = {
  scan: number;
  inputs: unknown;
  observed: Record<string, unknown>;
  expected: Record<string, unknown>;
  differences: string[];
};
type Result = {
  version: string;
  variables: string[];
  st: string;
  source_hash: string;
  trace: Trace[];
  first_difference: number | null;
  violations?: unknown[];
  signals?: string[];
  protocol_checks?: { name: string; trace: { scan: number; issues: string[]; owner: string | null }[] }[];
  comparison?: {
    status: string;
    target?: string;
    differences?: { scan: number; variable: string; iron: unknown; siemens: unknown }[];
  };
};

export function BlueprintTargetProbe({ project }: { project: BlueprintRecord }) {
  const stations = project.project.stations.filter((s) => !s.reserved);
  const probes = stations.flatMap((s) =>
    s.steps
      .filter((step) => step.wait && /\.Active\s+AND\s+/i.test(step.wait))
      .map((step) => ({
        label: s.name + " · " + step.name + " · 第 " + step.step + " 步",
        wait: step.wait,
        station: s.station,
        step: step.step,
        kind: "predicate",
      })),
  );
  if (stations.length === 2 && project.project.stations.length === 2 && !project.project.signal_count)
    probes.push({
      label: "双站请求与回执",
      wait: "持续启动、复位、再次启动",
      station: "",
      step: 0,
      kind: "handshake",
    });
  const [index, select] = useState(0);
  const [report, show] = useState<Result>();
  const [error, fail] = useState("");
  const [pending, busy] = useState(false);
  const [input, setInput] = useState("");
  const [capture, attach] = useState("");
  const probe = probes[index];
  if (!probe) return <p>此版本没有可单独验证的双路反馈条件或纯端口双站交接。尚不支持整机运行。</p>;
  async function run() {
    busy(true);
    show(undefined);
    fail("");
    try {
      show(
        await blueprintApi<Result>(project.project_id, "/targets/probe", "POST", {
          spec_hash: project.spec_hash,
          ...probe,
          samples: input.trim() ? JSON.parse(input) : [],
          capture: capture.trim() ? JSON.parse(capture) : {},
        }),
      );
    } catch (err) {
      fail(err instanceof Error ? err.message : String(err));
    } finally {
      busy(false);
    }
  }
  return (
    <section className="bp-delivery">
      <h2>跨平台验证 · IronPLC</h2>
      <p>
        使用已保存的版本 {project.spec_hash.slice(0, 12)}。本机编译并运行所选逻辑，与
        {probe.kind === "predicate" ? "条件预期" : "蓝图回放"}逐次比较。仅验证所选逻辑。
      </p>
      <label>
        验证范围{" "}
        <select
          value={index}
          disabled={pending}
          onChange={(e) => {
            select(+e.target.value);
            show(undefined);
            fail("");
            setInput("");
            attach("");
          }}
        >
          {probes.map((item, i) => (
            <option value={i} key={i}>
              {item.label}
            </option>
          ))}
        </select>
      </label>
      <p>
        <code>{probe.wait}</code>
      </p>
      <details>
        <summary>自定义输入 · 最多 64 次扫描</summary>
        <p>
          {probe.kind === "predicate"
            ? "按条件中的顺序填写 a 和 b，表示驱动处理后的状态。null 表示缺测，dt_ms 表示模拟间隔。留空会测试缺测、两路不一致、均接通和均断开。"
            : "每次扫描填写 start 布尔值。留空会执行两个启动周期。"}
        </p>
        <textarea
          aria-label="自定义扫描输入"
          rows={4}
          value={input}
          disabled={pending}
          style={{ width: "100%" }}
          placeholder={probe.kind === "predicate" ? '[{"a":true,"b":null,"dt_ms":100}]' : '[{"start":true}]'}
          onChange={(e) => {
            setInput(e.target.value);
            show(undefined);
          }}
        />
      </details>
      <details>
        <summary>附加西门子观测记录（可选）</summary>
        <p>
          粘贴独立采集的 JSON，需包含 target、project_id、spec_hash、job_id、source_sha256、probe、scope 和
          trace。单个条件需包含 station、step。导入记录的来源由提供者核实。
        </p>
        <textarea
          aria-label="西门子观测记录"
          rows={4}
          maxLength={250000}
          disabled={pending}
          value={capture}
          onChange={(e) => {
            attach(e.target.value);
            show(undefined);
          }}
          style={{ width: "100%" }}
        />
      </details>
      <button
        type="button"
        className="bp-primary"
        disabled={pending || !project.spec_hash}
        onClick={() => void run()}
      >
        {pending ? "编译和运行中…" : "运行离线对照"}
      </button>
      {error && <p role="alert">{error}</p>}
      {report && (
        <>
          <h3>
            {report.first_difference
              ? "第 " + report.first_difference + " 次扫描首次分歧"
              : report.trace.length + " 次扫描与预期一致"}
          </h3>
          <p>
            IronPLC {report.version} · ST 指纹 {report.source_hash.slice(0, 12)} {report.signals?.join(" / ")}{" "}
            {report.violations?.length ? " · 握手违规 " + report.violations.length + " 次" : ""}
          </p>
          <div style={{ overflow: "auto", maxHeight: 390 }}>
            <table style={{ width: "100%", textAlign: "left" }}>
              <thead>
                <tr>
                  <th>扫描</th>
                  <th>输入</th>
                  {report.variables.map((k) => (
                    <th key={k}>
                      {(
                        { known: "输入齐全", met: "满足条件", elapsed_ms: "连续时长 ms" } as Record<
                          string,
                          string
                        >
                      )[k] || k}
                    </th>
                  ))}
                  <th>差异</th>
                </tr>
              </thead>
              <tbody>
                {report.trace.map((row) => (
                  <tr key={row.scan}>
                    <td>{row.scan}</td>
                    <td>
                      <code>{JSON.stringify(row.inputs)}</code>
                    </td>
                    {report.variables.map((k) => (
                      <td key={k}>
                        {row.observed.known === false && k === "met" ? "未知" : String(row.observed[k])}
                      </td>
                    ))}
                    <td>{row.differences.map((k) => k + " 预期 " + row.expected[k]).join("、") || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>
            {report.comparison?.status === "matched"
              ? "导入的 " + report.comparison.target + " 记录与本次试验的观测量一致"
              : report.comparison?.status === "different"
                ? "导入记录与本次试验有差异"
                : "西门子运行轨迹待采集，尚不能判定两种目标一致。"}
          </p>
          {report.comparison?.differences?.slice(0, 1).map((d) => (
            <p key={d.variable}>
              首次差异 · 第 {d.scan} 次扫描 {d.variable} · IronPLC {String(d.iron)} / 西门子{" "}
              {String(d.siemens)}
            </p>
          ))}
          {report.protocol_checks && (
            <details>
              <summary>交接协议反例 · 独立规则检查</summary>
              <p>以下使用模拟信号检查请求保留与回执复位。未给生成程序增加取消或抢占动作。</p>
              {report.protocol_checks.map((c) => (
                <p key={c.name}>
                  {c.name} ·{" "}
                  {c.trace
                    .filter((t) => t.issues.length)
                    .map(
                      (t) =>
                        "第 " +
                        t.scan +
                        " 次 · " +
                        t.issues.join("、") +
                        (t.owner ? " · 当前占用 " + t.owner : ""),
                    )
                    .join(" / ") || "正常完成"}
                </p>
              ))}
            </details>
          )}
          <details>
            <summary>查看生成的 ST</summary>
            <pre style={{ maxHeight: 300, overflow: "auto" }}>{report.st}</pre>
          </details>
          <a
            href={
              "data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify(report, null, 2))
            }
            download={"probe-" + report.source_hash.slice(0, 12) + ".json"}
          >
            导出源码与逐扫描记录
          </a>
        </>
      )}
    </section>
  );
}
