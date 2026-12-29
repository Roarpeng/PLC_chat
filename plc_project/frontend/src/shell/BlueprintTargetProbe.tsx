import { useEffect, useState } from "react";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";

export type ProbeTarget = {
  label?: string;
  wait?: string;
  expression?: string;
  station?: string;
  station_name?: string;
  step?: number;
  step_name?: string;
  kind: "predicate" | "handshake" | string;
  handshake?: string;
  stations?: string[];
  station_pair?: [string, string];
  request?: string;
  ack?: string;
  runnable?: boolean;
};

export function formatProbeTargetLabel(item: ProbeTarget): string {
  if (item.label) return item.label;
  if (item.kind === "predicate") {
    const st = item.station_name || item.station || "工站";
    const stepPart = item.step != null ? `第 ${item.step} 步` : "";
    return [st, item.step_name, stepPart].filter(Boolean).join(" · ");
  }
  const pair = (item.station_pair || item.stations || []).join(" ↔ ");
  return [item.handshake || "双站请求与回执", pair].filter(Boolean).join(" · ");
}

export type ProbeStatusResponse = {
  available?: boolean;
  iron_available?: boolean;
  version?: string;
  reason?: string;
  error?: string;
  message?: string;
  iron?: {
    available?: boolean;
    version?: string;
    reason?: string;
  };
  probe_targets?: ProbeTarget[];
  targets?: ProbeTarget[];
};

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

/** 仅在后端 /targets/probe/status 不可用（如离线单测 mock）时的本地兜底投影。 */
export function computeFallbackProbeTargets(project: BlueprintRecord): ProbeTarget[] {
  const stations = (project.project?.stations || []).filter((s) => !s.reserved);
  const probes: ProbeTarget[] = stations.flatMap((s) =>
    s.steps
      .filter((step) => {
        if (!step.wait || step.stable) return false;
        const clean = step.wait.replace(/^\(+|\)+$/g, "").trim();
        if (/\bPort\./i.test(clean)) return false;
        const parts = clean.split(/\s+AND\s+/i);
        return (
          parts.length === 2 &&
          parts.every((part) => /^(?:NOT\s+)?[A-Za-z_]\w*\.(?:Active|AtA|AtB)$/i.test(part.trim()))
        );
      })
      .map((step) => ({
        label: s.name + " · " + step.name + " · 第 " + step.step + " 步",
        wait: step.wait,
        station: s.station,
        step: step.step,
        kind: "predicate",
      })),
  );
  const hasHandshake = Object.keys(project.project?.handshakes || {}).length > 0;
  if (stations.length >= 2 && (hasHandshake || (stations.length === 2 && !project.project.signal_count))) {
    probes.push({
      label: "双站请求与回执",
      wait: "持续启动、复位、再次启动",
      station: "",
      step: 0,
      kind: "handshake",
    });
  }
  return probes;
}

export function TargetProbeView({
  project,
  statusLoading,
  ironAvailable,
  ironVersion,
  ironReason,
  usingFallback,
  probes,
  index,
  pending,
  input,
  capture,
  error,
  report,
  onSelectIndex,
  onInputChange,
  onCaptureChange,
  onRun,
}: {
  project: BlueprintRecord;
  statusLoading: boolean;
  ironAvailable: boolean | null;
  ironVersion: string;
  ironReason: string;
  usingFallback: boolean;
  probes: ProbeTarget[];
  index: number;
  pending: boolean;
  input: string;
  capture: string;
  error: string;
  report?: Result;
  onSelectIndex: (idx: number) => void;
  onInputChange: (val: string) => void;
  onCaptureChange: (val: string) => void;
  onRun: () => void;
}) {
  const probe = probes[index];
  const probeBlockedByIron = ironAvailable === false;
  return (
    <section className="bp-delivery">
      <div className="bp-split-line">
        <h2>跨平台验证 · IronPLC</h2>
        {statusLoading ? (
          <span className="bp-badge">检测 IronPLC 工具链…</span>
        ) : ironAvailable === true ? (
          <span className="bp-pill bp-pill--ok">
            ironplcc.exe 已就绪{ironVersion ? ` (v${ironVersion})` : ""}
          </span>
        ) : ironAvailable === false ? (
          <span className="bp-pill bp-pill--danger">ironplcc.exe 不可用</span>
        ) : (
          <span className="bp-pill bp-pill--warn">离线回退预览</span>
        )}
      </div>

      {ironAvailable === false && (
        <p className="bp-alert-banner" role="alert">
          IronPLC 编译器（ironplcc.exe）当前不可用：{ironReason || "未检测到已校验的可执行文件"}。为避免无效请求报错，已禁用在线对照执行。
        </p>
      )}
      {usingFallback && ironReason && <p className="bp-muted">{ironReason}</p>}

      {statusLoading ? (
        <p role="status">正在校验可运行的跨平台验证范围…</p>
      ) : !probe ? (
        <p>此版本经后端核对后暂无可单独验证的双路反馈条件或双站握手交接。尚不支持整机运行。</p>
      ) : (
        <>
          <p>
            使用已保存的版本 {project.spec_hash.slice(0, 12)}。本机编译并运行所选逻辑，与
            {probe.kind === "predicate" ? "条件预期" : "蓝图回放"}逐次比较。仅验证后端已确认的逻辑范围。
          </p>
          <label>
            验证范围{" "}
            <select
              aria-label="验证范围"
              value={index}
              disabled={pending}
              onChange={(e) => onSelectIndex(+e.target.value)}
            >
              {probes.map((item, i) => (
                <option value={i} key={`${item.kind}:${item.station || ""}:${item.step ?? i}`}>
                  {formatProbeTargetLabel(item)}
                </option>
              ))}
            </select>
          </label>
          <p>
            <code>{probe.wait || probe.expression || formatProbeTargetLabel(probe)}</code>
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
              onChange={(e) => onInputChange(e.target.value)}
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
              onChange={(e) => onCaptureChange(e.target.value)}
              style={{ width: "100%" }}
            />
          </details>
          <button
            type="button"
            className="bp-primary"
            disabled={pending || !project.spec_hash || probeBlockedByIron}
            onClick={onRun}
          >
            {pending ? "编译和运行中…" : probeBlockedByIron ? "IronPLC 不可用" : "运行离线对照"}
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
        </>
      )}
    </section>
  );
}

export function BlueprintTargetProbe({ project }: { project: BlueprintRecord }) {
  const [statusLoading, setStatusLoading] = useState(true);
  const [ironAvailable, setIronAvailable] = useState<boolean | null>(null);
  const [ironVersion, setIronVersion] = useState("");
  const [ironReason, setIronReason] = useState("");
  const [usingFallback, setUsingFallback] = useState(false);
  const [probes, setProbes] = useState<ProbeTarget[]>([]);

  const [index, select] = useState(0);
  const [report, show] = useState<Result>();
  const [error, fail] = useState("");
  const [pending, busy] = useState(false);
  const [input, setInput] = useState("");
  const [capture, attach] = useState("");

  useEffect(() => {
    let active = true;
    setStatusLoading(true);
    setUsingFallback(false);
    setIronReason("");
    select(0);
    show(undefined);
    fail("");

    blueprintApi<ProbeStatusResponse>(project.project_id, "/targets/probe/status")
      .then((res) => {
        if (!active) return;
        const avail = res.iron_available ?? res.available ?? res.iron?.available ?? true;
        const ver = res.version ?? res.iron?.version ?? "";
        const why = res.reason ?? res.error ?? res.message ?? res.iron?.reason ?? "";
        const targets = res.probe_targets ?? res.targets ?? [];
        setIronAvailable(Boolean(avail));
        setIronVersion(ver);
        setIronReason(why);
        setProbes(targets);
        setUsingFallback(false);
      })
      .catch(() => {
        if (!active) return;
        setIronAvailable(null);
        setIronVersion("");
        setIronReason("未获取到后端探针状态，已回退本地条件预览");
        setProbes(computeFallbackProbeTargets(project));
        setUsingFallback(true);
      })
      .finally(() => {
        if (active) setStatusLoading(false);
      });

    return () => {
      active = false;
    };
  }, [project.project_id, project.spec_hash]);

  const probe = probes[index];
  const probeBlockedByIron = ironAvailable === false;

  async function run() {
    if (!probe || probeBlockedByIron) return;
    busy(true);
    show(undefined);
    fail("");
    try {
      show(
        await blueprintApi<Result>(project.project_id, "/targets/probe", "POST", {
          spec_hash: project.spec_hash,
          kind: probe.kind,
          station: probe.station || "",
          step: probe.step ?? 0,
          wait: probe.wait || probe.expression || "",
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
    <TargetProbeView
      project={project}
      statusLoading={statusLoading}
      ironAvailable={ironAvailable}
      ironVersion={ironVersion}
      ironReason={ironReason}
      usingFallback={usingFallback}
      probes={probes}
      index={index}
      pending={pending}
      input={input}
      capture={capture}
      error={error}
      report={report}
      onSelectIndex={(next) => {
        select(next);
        show(undefined);
        fail("");
        setInput("");
        attach("");
      }}
      onInputChange={(val) => {
        setInput(val);
        show(undefined);
      }}
      onCaptureChange={(val) => {
        attach(val);
        show(undefined);
      }}
      onRun={() => void run()}
    />
  );
}
