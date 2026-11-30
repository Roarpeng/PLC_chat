import React, { useRef, useState } from "react";
import { requestPlc } from "../lib/plcGateway";
import { GF_API } from "../state/greenfield";

interface Cell {
  version: number;
  resources: Record<string, string>;
  decisions: Record<string, unknown>;
}
interface Review {
  manifest: { spec_hash: string; status: string; blocking_questions: string[] };
  artifacts: Record<string, string>;
  diffs: Record<string, string>;
  scenario: Record<string, unknown>[];
}
interface TraceEvent {
  phase: string; kind: string; task: string; tool: string; value: string;
  pending: string[]; active: string; point: string;
}
interface Replay { spec_hash: string; run: { phase: string; trace: TraceEvent[] } }
const labels: Record<string, string> = {
  taking: "取工具", to_work: "前往作业位", working: "作业", pausing: "等待暂停确认",
  service: "处理更换请求", await_resume: "等待上位机恢复点", returning: "返回恢复点",
  await_robot_resume: "等待恢复确认", completed: "完成待应答", idle: "等待任务", fault: "故障锁定",
};

export function ToolCellCard({ sessionId, cell, hash }: { sessionId: string; cell: Cell; hash: string }) {
  const [review, setReview] = useState<Review | null>(null);
  const [tab, setTab] = useState<"overview" | "replay" | "source" | "diff">("overview");
  const [events, setEvents] = useState("");
  const [points, setPoints] = useState("P30");
  const [trace, setTrace] = useState<TraceEvent[]>([]);
  const [cursor, setCursor] = useState(0);
  const [file, setFile] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const timeline = useRef<HTMLDivElement>(null);
  const serviceName = (name: string) => ({ battery: "换电", attachment: "换附件" }[name] || name);
  const tabs = { overview: "工艺概览", replay: "场景回放", source: "工程源码", diff: "版本差异" } as const;

  async function loadReview(destination: typeof tab = "replay") {
    setBusy(true);
    setError("");
    try {
      const result = await requestPlc<Review>(`${GF_API}/tool-cell/review?session_id=${encodeURIComponent(sessionId)}`);
      if (result.manifest.spec_hash !== hash) throw new Error("这份草案已有新版本，请在对话中选择最新草案");
      setReview(result);
      setEvents(JSON.stringify(result.scenario, null, 2));
      setTrace([]);
      setCursor(0);
      setFile(Object.keys(result.artifacts)[0] || "");
      setTab(destination);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function simulate() {
    setBusy(true);
    setError("");
    setTrace([]);
    setCursor(0);
    try {
      const parsed: unknown = JSON.parse(events);
      if (!Array.isArray(parsed)) throw new Error("场景事件必须是数组");
      const result = await requestPlc<Replay>(`${GF_API}/tool-cell/replay`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, expected_hash: hash, events: parsed,
          valid_points: points.split(",").map(p => p.trim()).filter(Boolean) }),
      });
      setTrace(result.run.trace);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  function selectStep(index: number) {
    setCursor(index);
    const row = timeline.current?.children[index] as HTMLElement | undefined;
    if (row && timeline.current) {
      timeline.current.scrollTo({
        top: Math.max(0, row.offsetTop - timeline.current.clientHeight / 2 + row.offsetHeight / 2),
        behavior: "smooth",
      });
    }
  }

  function download(name: string, text: string) {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name.split("/").pop() || "artifact.txt";
    anchor.click();
    URL.revokeObjectURL(url);
  }

  const current = trace[cursor];
  const decisionsReady = ["battery_on_tool", "service_order", "dispatch", "resume_owner"]
    .every(key => key in cell.decisions);
  const order = cell.decisions.service_order;
  const files = tab === "diff" ? review?.diffs ?? {} : review?.artifacts ?? {};
  const activeFile = file in files ? file : Object.keys(files)[0] || "";
  const nearby = trace.slice(Math.max(0, cursor - 1), cursor + 2);
  const rules = [
    ["电池归属", cell.decisions.battery_on_tool === true ? "随当前工具移动" :
      cell.decisions.battery_on_tool === false ? "独立于工具" : "待确认"],
    ["双请求顺序", Array.isArray(order) ? order.map(serviceName).join(" → ") : "待确认"],
    ["任务派发", cell.decisions.dispatch === "per_tool" ? "上位机逐把派发" :
      cell.decisions.dispatch === "batch" ? "整单派发" : "待确认"],
    ["恢复点", cell.decisions.resume_owner === "host" ? "由上位机指定" :
      cell.decisions.resume_owner === "controller" ? "由控制器指定" : "待确认"],
  ];

  return <article className="tc-workspace" aria-label="工具单元工艺审查">
    <header className="tc-heading">
      <div>
        <div className="tc-eyebrow">工艺草案 <span>v{cell.version}</span></div>
        <h1>KUKA 多工具作业单元</h1>
        <p>机器人取用工具执行任务，按需更换附件与电池。</p>
      </div>
      <div className="tc-heading-actions">
        <span className="tc-mode"><span />符号接口</span>
        {tab === "overview" && <button className="gf-btn gf-btn--primary"
          disabled={busy || !decisionsReady}
          title={decisionsReady ? "准备 J07 双请求测试场景" : "请先在对话中确认四项运行规则"}
          onClick={() => void loadReview("replay")}>{busy ? "准备场景…" : "准备回放 →"}</button>}
      </div>
    </header>
    <nav className="tc-tabs" aria-label="工艺审查内容">
      {(Object.keys(tabs) as Array<keyof typeof tabs>).map(key =>
        <button key={key} aria-pressed={tab === key} disabled={busy} onClick={() => {
          if (key !== "overview" && !review) void loadReview(key);
          else setTab(key);
        }}>{tabs[key]}</button>)}
    </nav>
    {error && <div className="tc-error" role="alert"><strong>操作未完成</strong><p>{error}</p></div>}

<div className="tc-content" key={tab}>
      {tab === "overview" && <div className="tc-overview">
        <section className="tc-section">
          <div className="tc-section-heading"><h2>单元构成</h2><span>{Object.keys(cell.resources).length} 个工艺角色</span></div>
          <div className="tc-resources">{Object.entries(cell.resources).map(([id, name]) =>
            <div className={id === "robot" ? "tc-resource tc-resource--robot" : "tc-resource"} key={id}>
              <span className="tc-resource-symbol" aria-hidden="true">{id === "robot" ? "↗" : "·"}</span>
              <span>{name}</span>
            </div>)}</div>
        </section>
        <section className="tc-section">
          <div className="tc-section-heading"><h2>已确认的运行规则</h2></div>
          <dl className="tc-rules">{rules.map(([name, value]) =>
            <div key={name}><dt>{name}</dt><dd className={value === "待确认" ? "tc-unresolved" : ""}>{value}</dd></div>)}</dl>
        </section>
        <section className="tc-binding-note"><h2>待现场绑定</h2>
          <p>暂停与锁紧反馈、更换机构动作、上位机报文及恢复点，仍需设备接口资料。</p>
          <p>可在对话中继续补充，所有决定会形成新的草案版本。</p>
        </section>
      </div>}

      {tab === "replay" && review && <div className="tc-replay">
        <div className="tc-replay-toolbar">
          <div><h2>J07 作业场景</h2><p>按事件逐步核对任务、工具与待办。</p></div>
          <button className="gf-btn gf-btn--primary" disabled={busy} onClick={() => void simulate()}>
            {busy ? "正在校验…" : trace.length ? "重新回放" : "校验并开始回放"}</button>
        </div>
        {current ? <div className="tc-playback">
          <div className="tc-playback-main">
            <div className="tc-task-meta"><span>任务 {current.task}</span><span>工具 {current.tool}</span>
              <span>{cursor + 1} / {trace.length}</span></div>
            <div className="tc-live-state"><span className="gf-status-dot" />
              <h2>{labels[current.phase] || current.phase}</h2>
              <p>{current.active ? "正在" + serviceName(current.active) :
                current.point ? "恢复点 " + current.point : "跟随已确认的调度规则"}</p>
            </div>
            <div className="tc-state-facts">
              <div><span>等待处理</span><strong>{(current.pending ?? []).map(serviceName).join("、") || "无待办"}</strong></div>
              <div><span>上位机恢复点</span><strong>{current.point || "尚未接收"}</strong></div>
            </div>
            <details className="tc-route-disclosure"><summary>查看相邻动作图</summary>
            <div className="tc-route-scroll"><svg className="tc-route" role="img" aria-label="任务事件轨迹" viewBox="0 0 660 112">
              {nearby.map((event, i) => <g key={i} transform={`translate(${i * 220}, 12)`}>
                {i > 0 && <path d="M -20 38 H 0" stroke="currentColor" />}
                <rect width="200" height="76" rx="8" className={event === current ? "tc-route-active" : ""} />
                <text x="16" y="32">{labels[event.phase] || event.phase}</text>
                <text className="tc-route-detail" x="16" y="56">{serviceName(event.value) || event.task}</text>
              </g>)}
            </svg></div></details>
            <div className="tc-step-controls">
              <button className="gf-btn" disabled={cursor === 0} onClick={() => selectStep(cursor - 1)}>← 上一步</button>
              <input type="range" aria-label="回放步骤" min={0} max={trace.length - 1}
                value={cursor} onChange={e => selectStep(Number(e.target.value))} />
              <button className="gf-btn" disabled={cursor === trace.length - 1}
                onClick={() => selectStep(cursor + 1)}>下一步 →</button>
            </div>
          </div>
          <div className="tc-event-list" ref={timeline} aria-label="事件列表">
            {trace.map((event, i) => <button key={i} aria-current={i === cursor ? "step" : undefined}
              onClick={() => setCursor(i)}>
              <span className="tc-event-dot" /><span><strong>{labels[event.phase] || event.phase}</strong>
                <small>{event.task} · {serviceName(event.value) || event.tool}</small></span>
            </button>)}
          </div>
        </div> : <div className="tc-replay-ready">
          <span className="tc-ready-symbol" aria-hidden="true">↗</span><h2>场景已准备</h2>
          <p>工具 B 执行 J07。附件与电池同时请求更换，确认服务顺序，再由上位机指定恢复点。</p>
        </div>}
        <details className="tc-advanced"><summary>编辑场景与恢复点</summary>
          <label>有效恢复点，逗号分隔
            <input value={points} onChange={e => { setPoints(e.target.value); setTrace([]); }} />
          </label>
          <label>场景事件<textarea aria-label="场景事件" rows={10} value={events}
            onChange={e => { setEvents(e.target.value); setTrace([]); }} /></label>
        </details>
        <p className="tc-footnote">当前回放使用符号反馈，现场动作与通信需独立联调。</p>
      </div>}

      {(tab === "source" || tab === "diff") && review && <div className="tc-source">
        <div className="tc-section-heading"><h2>{tab === "source" ? "确定性工程产物" : "与上一可回放草案比较"}</h2></div>
        {Object.keys(files).length ? <>
          <nav className="tc-file-list" aria-label="工程文件">{Object.keys(files).map(name =>
            <button key={name} title={name} aria-pressed={activeFile === name}
              onClick={() => setFile(name)}>{name.split("/").pop()}</button>)}</nav>
          <div className="tc-code-heading"><span>{activeFile}</span>
            <button className="gf-btn" onClick={() => download(activeFile, files[activeFile])}>下载文件</button>
          </div>
          <pre className="tc-code"><code>{files[activeFile]}</code></pre>
        </> : <p className="tc-empty-note">当前草案没有文件差异。</p>}
      </div>}
      {busy && !review && <div className="tc-loading" role="status">正在读取当前版本的场景与工程产物…</div>}
    </div>
  </article>;
}
