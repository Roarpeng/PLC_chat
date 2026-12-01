import { useEffect, useRef, useState } from "react";
import { requestPlc } from "../lib/plcGateway";
import {
  STATION_API, downloadArchive, firstTraceDifference, kukaScans, postStation, sameFiles,
  type NativeJob, type Proposal, type ReplayResult, type StationPreview, type Version,
  type Workspace, type WorkspaceFiles,
} from "../state/stationWorkspace";
import "./af-workspace.css";

interface Props { onBack?: () => void; onLegacy?: () => void; initialPrompt?: string }
type Page = "process" | "replay" | "delivery";
type SourceTab = "yaml" | "scl" | "signals" | "alarms";
const DRAFT_KEY = "af-station-workspace-draft-v1";
const UI_KEY = "af-station-workspace-view-v1";
function rememberedView(): { station?: string; step?: number; page?: Page } {
  try { return JSON.parse(sessionStorage.getItem(UI_KEY) || "{}") || {}; }
  catch { return {}; }
}
const short = (value: string) => value.slice(0, 12);
const display = (value: unknown) => value === null || value === undefined ? "未设置" : String(value);
const date = (value?: string) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "已有验收记录";

function exportText(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url; link.download = name; link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function AfWorkspace({ onBack, onLegacy, initialPrompt = "" }: Props) {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [files, setFiles] = useState<WorkspaceFiles>({});
  const [preview, setPreview] = useState<StationPreview | null>(null);
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [stationId, setStationId] = useState(() => rememberedView().station || "");
  const [stepNo, setStepNo] = useState<number | null>(() => rememberedView().step ?? null);
  const [page, setPage] = useState<Page>(() => {
    const saved = rememberedView().page;
    return saved === "replay" || saved === "delivery" ? saved : "process";
  });
  const [prompt, setPrompt] = useState(initialPrompt);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [versions, setVersions] = useState<Version[]>([]);
  const [jobs, setJobs] = useState<NativeJob[]>([]);
  const [drawer, setDrawer] = useState(false);
  const [sourceTab, setSourceTab] = useState<SourceTab>("yaml");
  const [sourceFile, setSourceFile] = useState("");
  const [selectedYaml, setSelectedYaml] = useState("");
  const [sourceLine, setSourceLine] = useState(1);
  const [editField, setEditField] = useState("stable_ms");
  const [editValue, setEditValue] = useState("500");
  const [scenario, setScenario] = useState("battery");
  const [scansText, setScansText] = useState(() => JSON.stringify(kukaScans(true), null, 2));
  const [replay, setReplay] = useState<{ before: ReplayResult; after: ReplayResult } | null>(null);
  const [traceIndex, setTraceIndex] = useState(0);
  const mounted = useRef(true);
  const editing = !workspace || !sameFiles(files, workspace.files) || Boolean(proposal);
  const view = proposal?.preview || preview;
  const project = view?.project || workspace?.project;
  const station = project?.stations.find(item => item.station === stationId) || project?.stations[0];
  const step = station?.steps.find(item => item.step === stepNo) || station?.steps[0];
  const currentStationId = station?.station || "";
  const effectiveFiles = proposal?.files || files;
  const activeJob = jobs.find(job => job.state === "running");
  const matchesCurrentSource = (job: NativeJob) => job.spec_hash === workspace?.spec_hash &&
    job.receipt?.source_sha256 === preview?.source_sha256;
  const latestJob = jobs.find(job => matchesCurrentSource(job));

  async function refreshRecords() {
    const [history, delivery] = await Promise.all([
      requestPlc<{ versions: Version[] }>(`${STATION_API}/versions`),
      requestPlc<{ jobs: NativeJob[] }>(`${STATION_API}/jobs`),
    ]);
    if (mounted.current) { setVersions(history.versions); setJobs(delivery.jobs); }
  }

  async function load(restoreDraft: boolean) {
    const data = await requestPlc<Workspace>(STATION_API);
    let source = data.files;
    let restoredPrompt = initialPrompt;
    if (restoreDraft) {
      try {
        const saved = JSON.parse(localStorage.getItem(DRAFT_KEY) || "null");
        if (saved?.base_hash === data.spec_hash && saved.files && typeof saved.files === "object") {
          source = saved.files;
          restoredPrompt = typeof saved.prompt === "string" ? saved.prompt : initialPrompt;
          setNotice("已恢复本机尚未保存的草稿");
        } else if (saved) setNotice("本机草稿基准已过期，已载入当前版本");
      } catch { /* A damaged local draft must not prevent opening the project. */ }
    }
    let result: StationPreview;
    try { result = await postStation<StationPreview>("/preview", { files: source }); }
    catch (caught) {
      if (sameFiles(source, data.files)) {
        setWorkspace(data); setFiles(source); setDrawer(true);
        throw caught;
      }
      source = data.files;
      result = await postStation<StationPreview>("/preview", { files: source });
      setNotice("本机草稿未通过预检，已载入当前保存版本");
    }
    if (!mounted.current) return;
    setWorkspace(data); setFiles(source); setPreview(result); setProposal(null); setReplay(null);
    setPrompt(restoredPrompt); setStationId(previous => previous || result.project.stations[0]?.station || "");
    await refreshRecords();
  }

  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { await action(); }
    catch (caught) { if (mounted.current) setError(caught instanceof Error ? caught.message : String(caught)); }
    finally { if (mounted.current) setBusy(false); }
  }

  useEffect(() => {
    mounted.current = true;
    void run(() => load(true));
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!workspace) return;
    const timer = window.setTimeout(() => {
      try {
        if (sameFiles(files, workspace.files) && !proposal && !prompt.trim()) localStorage.removeItem(DRAFT_KEY);
        else localStorage.setItem(DRAFT_KEY, JSON.stringify({
          base_hash: workspace.spec_hash, files: proposal?.files || files, prompt,
        }));
      } catch { setNotice("浏览器存储空间不足，请保存版本或导出 YAML 保留草稿"); }
    }, 400);
    return () => window.clearTimeout(timer);
  }, [workspace, files, proposal, prompt]);

  useEffect(() => {
    try { sessionStorage.setItem(UI_KEY, JSON.stringify({ station: stationId, step: stepNo, page })); }
    catch { /* The workspace remains usable when browser storage is disabled. */ }
  }, [stationId, stepNo, page]);

  useEffect(() => {
    if (!activeJob) return;
    const timer = window.setInterval(() => {
      void requestPlc<NativeJob>(`${STATION_API}/native/${activeJob.job_id}`).then(result => {
        if (mounted.current) setJobs(previous => previous.map(item => item.job_id === result.job_id ? result : item));
      }).catch(caught => { if (mounted.current) setError(String(caught)); });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [activeJob?.job_id]);

  function selectStep(number: number) {
    setStepNo(number); setPage("process"); setSourceLine(1); setSelectedYaml("");
  }

  function submitProposal(changes?: Record<string, string | number>) {
    if (!station || !step) return;
    void run(async () => {
      const result = await postStation<Proposal | { kind: "clarify"; message: string }>("/propose", {
        files, station: currentStationId, step: step.step, prompt, changes,
      });
      if (result.kind === "clarify") { setNotice(result.message); return; }
      if (!result.changes.length) { setNotice("该步骤已是这个配置"); return; }
      setProposal(result); setReplay(null); setPage("process");
    });
  }

  function saveVersion() {
    if (!workspace) return;
    void run(async () => {
      await postStation("/save", {
        files: effectiveFiles, expected_hash: workspace.spec_hash,
        label: proposal ? `${proposal.station} 步骤 ${proposal.step} · ${proposal.prompt || proposal.changes.map(item => item.label).join("、")}` : "源码编辑与版本恢复",
      });
      localStorage.removeItem(DRAFT_KEY);
      await load(false); setPage("delivery"); setNotice("新版本已保存，可构建此版本的 V19 工程");
    });
  }

  function previewFiles() {
    void run(async () => {
      setPreview(await postStation<StationPreview>("/preview", { files }));
      setProposal(null); setReplay(null); setNotice("预检通过，已更新工艺与源码");
    });
  }

  function replayVersions() {
    if (!workspace) return;
    void run(async () => {
      const scans: unknown = JSON.parse(scansText);
      if (!Array.isArray(scans)) throw new Error("扫描序列必须是 JSON 数组");
      const [before, after] = await Promise.all([
        postStation<ReplayResult>("/replay", { files: workspace.files, station: currentStationId, scans }),
        postStation<ReplayResult>("/replay", { files: effectiveFiles, station: currentStationId, scans }),
      ]);
      setReplay({ before, after }); setTraceIndex(Math.max(0, firstTraceDifference(before, after)));
    });
  }

  function restoreVersion(hash: string) {
    void run(async () => {
      const result = await requestPlc<{ files: WorkspaceFiles }>(`${STATION_API}/versions/${hash}`);
      setPreview(await postStation<StationPreview>("/preview", { files: result.files }));
      setFiles(result.files); setProposal(null); setReplay(null); setPage("process");
      setNotice(`已载入版本 ${short(hash)} 为草稿，保存后才应用到当前工程`);
    });
  }

  async function importFiles(items: FileList | null) {
    if (!items) return;
    const next = { ...files };
    for (const item of Array.from(items)) {
      const key = item.name === "cell.yaml" || item.name === "af-driver-registry.yaml"
        ? item.name : /^[A-Za-z0-9_-]+\.yaml$/.test(item.name) ? `stations/${item.name}` : "";
      if (!key) throw new Error(`不支持的文件 ${item.name}`);
      next[key] = await item.text();
    }
    const result = await postStation<StationPreview>("/preview", { files: next });
    setFiles(next); setPreview(result); setProposal(null); setReplay(null); setNotice("YAML 已导入草稿，请审查后保存版本");
  }

  const sclNames = Object.keys(view?.scl || {});
  const sclFile = sourceFile in (view?.scl || {}) ? sourceFile : sclNames.find(name => name.endsWith(`_${currentStationId}_Sequence.scl`)) || sclNames[0] || "";
  const yamlFile = selectedYaml in effectiveFiles ? selectedYaml : station?.file || "cell.yaml";
  const location = view?.source_map.entries.find(item => item.scl_file === sclFile && item.scl_line === sourceLine);
  const traceLength = replay ? Math.max(replay.before.trace.length, replay.after.trace.length) : 0;

  return <div className="af-studio" data-ui="af-workspace" aria-label="工站工程工作台">
    <header className="af-studio__header">
      {onBack && <button className="af-icon-button" onClick={onBack} aria-label="返回项目首页">←</button>}
      <div className="af-project-title"><span>工程工作台</span><h1>{project?.title || "正在载入工程"}</h1></div>
      <div className="af-version-label"><span>{workspace ? `当前版本 ${short(workspace.spec_hash)}` : "载入中"}</span>
        <strong>{editing ? "有待保存修改" : latestJob?.state === "done" ? "此版本已有归档" : "当前版本已保存"}</strong></div>
      <button onClick={() => setDrawer(value => !value)} aria-expanded={drawer}>{drawer ? "收起工程详情" : "工程详情"}</button>
    </header>
    {error && <div className="af-feedback af-feedback--error" role="alert">{error}<button onClick={() => setError("")} aria-label="关闭错误">×</button></div>}
    {notice && <div className="af-feedback" role="status">{notice}</div>}
    <div className={`af-studio__body${drawer ? " af-studio__body--details" : ""}`}>
      <aside className="af-studio__nav" aria-label="工站与版本">
        <div className="af-nav-heading">工站</div>
        {project?.stations.map(item => <button key={item.station} className="af-station-button" aria-pressed={currentStationId === item.station}
          disabled={busy} onClick={() => { setStationId(item.station); setStepNo(null); setReplay(null); setSelectedYaml(""); }}>
          <strong>{item.station}</strong><span>{item.name}</span></button>)}
        <div className="af-nav-heading">步骤 <span>{station?.steps.length || 0}</span></div>
        <nav className="af-step-list" aria-label="工站步骤">{station?.steps.map(item => <button key={item.step}
          aria-current={step?.step === item.step ? "step" : undefined} onClick={() => selectStep(item.step)}>
          <span>{item.step}</span><span>{item.name || "未命名步骤"}</span></button>)}</nav>
        <details className="af-history"><summary>版本记录 · {versions.length}</summary>
          {versions.map(item => <button key={item.spec_hash} disabled={busy} onClick={() => restoreVersion(item.spec_hash)}>
            <strong>{short(item.spec_hash)}{item.spec_hash === workspace?.spec_hash ? " · 当前" : ""}</strong>
            <span>{item.label}</span><time>{date(item.created_at)}</time></button>)}</details>
        {onLegacy && <button className="af-legacy-link" onClick={onLegacy}>打开旧版草案工具</button>}
      </aside>
      <main className="af-studio__main">
        <div className="af-main-tabs" role="tablist" aria-label="工站工作区">
          {([["process", "工艺审查"], ["replay", "场景回放"], ["delivery", "工程交付"]] as const).map(([id, title]) =>
            <button key={id} id={`af-tab-${id}`} role="tab" aria-selected={page === id} aria-controls={`af-panel-${id}`}
              onClick={() => setPage(id)}>{title}</button>)}
        </div>
        <section id="af-panel-process" role="tabpanel" aria-labelledby="af-tab-process" hidden={page !== "process"}>
          <div className="af-section-heading"><div><span>{currentStationId} / 步骤 {step?.step}</span><h2>{step?.name || "选择一个步骤"}</h2></div>
            <span className="af-pass">{view ? "规格预检通过" : "等待预检"}</span></div>
          {proposal && <article className="af-proposal" aria-label="变更审查卡">
            <div className="af-proposal__heading"><strong>{proposal.station} · 步骤 {proposal.step} 的修改提案</strong>
              <span>基于 {short(proposal.base_hash)}</span></div>
            {proposal.prompt && <p className="af-user-request">“{proposal.prompt}”</p>}
            {proposal.changes.map(change => <div className="af-change" key={change.field}><span>{change.label}</span>
              <del>{display(change.before)}</del><span aria-hidden="true">→</span><ins>{display(change.after)}</ins></div>)}
            {proposal.similar_steps.length > 0 && <p className="af-scope-note">同名步骤 {proposal.similar_steps.map(item => item.step).join("、")} 保留各自配置。此提案只修改步骤 {proposal.step}。</p>}
            <details><summary>查看 YAML 差异</summary><pre>{proposal.diff}</pre></details>
            <div className="af-action-row"><button onClick={() => setPage("replay")}>比较两版行为</button>
              <button className="af-primary" disabled={busy} onClick={saveVersion}>保存为新版本</button>
              <button disabled={busy} onClick={() => { setProposal(null); setReplay(null); }}>撤销提案</button></div>
          </article>}
          {step && <>
            <dl className="af-step-properties"><div><dt>进入时执行</dt><dd>{step.do.length ? step.do.map((item, index) => <code key={index}>{item.call || (item.set ? `${item.set} ← ${display(item.value)}` : `如果 ${item.if}`)}</code>) : "无需进入动作"}</dd></div>
              <div><dt>离开条件</dt><dd><code>{step.wait || (step.after ? `等待 ${step.after}` : "执行后继续")}</code>
                {step.wait && <span> 连续保持 {step.stable || `${step.stable_ms} ms`}</span>}</dd></div>
              {step.timeout_ms !== null && step.timeout_ms !== undefined && <div><dt>超时</dt><dd>{step.timeout_ms} ms</dd></div>}
              <div><dt>满足后执行</dt><dd>{step.then.length ? step.then.map((item, index) => <code key={index}>{item.call || `${item.set} ← ${display(item.value)}`}</code>) : "完成当前步骤"}</dd></div>
            </dl>
            <div className="af-transition" aria-label="步骤去向"><span>当前 {step.step}</span><span>→</span>
              {step.call && station?.sequences[step.call] !== undefined ? <button onClick={() => selectStep(station.sequences[step.call!])}>调用 {step.call} · {station.sequences[step.call]}</button>
                : step.return ? <span>返回调用步骤</span> : step.next !== null && step.next !== undefined ? <button onClick={() => selectStep(step.next!)}>步骤 {step.next} · {station?.steps.find(item => item.step === step.next)?.name}</button> : <span>等待条件触发</span>}
            </div>
            {step.when.length > 0 && <details open><summary>条件分支 · {step.when.length}</summary><ul className="af-branches">{step.when.map((handler, index) =>
              <li key={index}><code>{handler.if}</code><span>{handler.alarm ? `${handler.alarm.component} / ${handler.alarm.problem}` : handler.call ? `调用 ${handler.call}` : handler.goto !== null && handler.goto !== undefined ? `跳转步骤 ${handler.goto}` : "更新状态"}</span></li>)}</ul></details>}
            <details className="af-step-edit"><summary>编辑步骤参数</summary><form className="af-parameter-form" onSubmit={event => {
              event.preventDefault(); const numeric = ["stable_ms", "timeout_ms", "next"].includes(editField);
              if (numeric && (!Number.isInteger(Number(editValue)) || !editValue.trim())) { setError("请输入整数"); return; }
              submitProposal({ [editField]: numeric ? Number(editValue) : editValue });
            }}><label>字段<select value={editField} onChange={event => setEditField(event.target.value)}>
              <option value="stable_ms">连续确认时间（ms）</option><option value="timeout_ms">超时时间（ms）</option><option value="name">步骤名称</option><option value="wait">等待条件</option><option value="next">后继步骤</option></select></label>
              <label>修改为<input value={editValue} required onChange={event => setEditValue(event.target.value)} /></label>
              <button disabled={busy || Boolean(proposal)}>生成修改提案</button></form></details>
          </>}
          {!proposal && editing && <div className="af-action-row"><button className="af-primary" disabled={busy || !preview} onClick={saveVersion}>保存草稿为新版本</button></div>}
        </section>
        <section id="af-panel-replay" role="tabpanel" aria-labelledby="af-tab-replay" hidden={page !== "replay"}>
          <div className="af-section-heading"><div><span>{currentStationId} / 行为验证</span><h2>比较同一组输入下的步骤与命令</h2></div></div>
          <p className="af-supporting">按扫描周期解释工站规格，设备反馈由场景输入提供。</p>
          <div className="af-action-row"><label>场景<select value={scenario} onChange={event => {
            setScenario(event.target.value); setReplay(null);
            if (event.target.value !== "custom") setScansText(JSON.stringify(kukaScans(event.target.value === "battery"), null, 2));
          }}><option value="battery">KUKA 换电续作 · 首个完成脉冲 400 ms</option><option value="normal">KUKA 正常任务 · 末端已有任务工具</option><option value="custom">自定义扫描输入</option></select></label>
            <button className="af-primary" disabled={busy || !workspace} onClick={replayVersions}>回放并比较</button></div>
          <details><summary>查看或修改扫描输入</summary><textarea aria-label="回放 JSON 扫描序列" className="af-code-input" value={scansText}
            onChange={event => { setScansText(event.target.value); setScenario("custom"); setReplay(null); }} /></details>
          {replay && <div className="af-replay-results">
            <p role="status">{firstTraceDifference(replay.before, replay.after) < 0 ? "两版在本次输入下轨迹一致" : `首次差异在扫描 ${firstTraceDifference(replay.before, replay.after) + 1}`}</p>
            <label>扫描 {traceIndex + 1} / {traceLength}<input aria-label="回放扫描位置" type="range" min={0} max={Math.max(0, traceLength - 1)} value={traceIndex} onChange={event => setTraceIndex(Number(event.target.value))} /></label>
            <div className="af-trace-compare">{([["当前已保存版本", replay.before], ["待保存提案 / 草稿", replay.after]] as const).map(([label, result]) => {
              const scan = result.trace[traceIndex];
              return <article key={label}><span>{label} · {short(result.spec_hash)}</span><h3>{scan ? `${scan.step} · ${scan.name}` : "扫描已结束"}</h3>
                <p>{scan?.alarm || `状态 ${scan?.state || "—"} · 扳机 ${scan?.tool_on ? "接通" : "断开"}`}</p>
                {scan?.actions.map((action, index) => <code key={index}>{action.call}({action.args.map(display).join(", ")})</code>)}
                {scan && <button onClick={() => selectStep(scan.step)}>查看该步骤</button>}</article>;
            })}</div>
            <details><summary>完整轨迹与最终变量</summary><pre>{JSON.stringify(replay, null, 2)}</pre></details>
            <button onClick={() => exportText("replay.json", JSON.stringify(replay, null, 2))}>导出回放记录</button>
          </div>}
        </section>
        <section id="af-panel-delivery" role="tabpanel" aria-labelledby="af-tab-delivery" hidden={page !== "delivery"}>
          <div className="af-section-heading"><div><span>{project?.profile.tia_version} / 工程归档</span><h2>构建并交付当前版本</h2></div></div>
          <p className="af-supporting">{project?.signal_count} 路逻辑 IO 待现场绑定。工程归档附带原生编译与重开回执。</p>
          <div className="af-action-row"><button className="af-primary" disabled={busy || editing || Boolean(activeJob)} onClick={() => void run(async () => {
            const result = await postStation<{ job_id: string; spec_hash: string }>("/native", { expected_hash: workspace?.spec_hash });
            setJobs(previous => [{ ...result, state: "running", created_at: new Date().toISOString() }, ...previous]);
          })}>{activeJob ? "V19 构建进行中" : "构建此版本的 V19 工程"}</button>
            <button disabled={busy} onClick={() => void run(refreshRecords)}>刷新构建记录</button></div>
          {editing && <p className="af-scope-note">先保存新版本，再为该版本构建工程。</p>}
          {jobs.map(job => <article className="af-build-record" key={job.job_id}>
            <div className="af-build-record__heading"><strong>{short(job.spec_hash)} · {matchesCurrentSource(job) ? "当前版本" : job.spec_hash === workspace?.spec_hash ? "同规格的构建记录" : "历史版本"}</strong>
              <span>{job.state === "done" ? "归档验收通过" : job.state === "running" ? "原生构建中" : "构建失败"}</span></div>
            <time>{date(job.created_at)}</time>
            {job.state === "running" && <p role="status">正在调用 TIA Portal。首次运行或桥接更新后，如出现 Openness access 窗口，请在本机选择 Yes。</p>}
            {job.error && <details open><summary>构建诊断</summary><pre>{job.error}</pre></details>}
            {job.receipt && <><dl className="af-build-counts">{([["首次编译", job.receipt.compile], ["重开后编译", job.receipt.compile_after_reopen]] as const).map(([label, item]) =>
              <div key={label}><dt>{label}</dt><dd>{item ? `${item.errorCount ?? "未知"} 错误 · ${item.warningCount ?? "未知"} 警告` : "尚未取得回执"}</dd></div>)}</dl>
              {Boolean(job.receipt.compile?.messages?.length) && <details><summary>逐条编译消息</summary><pre>{JSON.stringify(job.receipt.compile?.messages, null, 2)}</pre></details>}
              <div className="af-action-row">{job.state === "done" && <button disabled={busy} onClick={() => void run(() => downloadArchive(job))}>下载此版本归档</button>}
                <button onClick={() => exportText(`receipt-${short(job.spec_hash)}.json`, JSON.stringify(job, null, 2))}>下载回执</button></div>
              {job.receipt.archive_sha256 && <details><summary>归档 SHA-256</summary><code className="af-break">{job.receipt.archive_sha256}</code></details>}</>}
          </article>)}
          {!jobs.length && <p className="af-empty">此工程尚无原生构建记录。</p>}
        </section>
        <form className="af-composer" onSubmit={event => { event.preventDefault(); submitProposal(); }}>
          <label htmlFor="af-process-request">修改 {currentStationId} / 步骤 {step?.step} · {step?.name}</label>
          <textarea id="af-process-request" value={prompt} onChange={event => setPrompt(event.target.value)} placeholder="例如：完成反馈连续保持半秒才允许续作" disabled={Boolean(proposal)} />
          <div><span>支持确认时间、超时与名称修改；更多字段可在步骤参数中编辑。</span><button className="af-primary" disabled={busy || !step || !prompt.trim() || Boolean(proposal)}>{busy ? "处理中…" : "生成修改提案"}</button></div>
        </form>
      </main>
      {drawer && <aside className="af-details" aria-label="工程详情">
        <div className="af-detail-tabs">{([["yaml", "YAML"], ["scl", "SCL"], ["signals", "信号"], ["alarms", "报警"]] as const).map(([id, title]) =>
          <button key={id} aria-pressed={sourceTab === id} onClick={() => setSourceTab(id)}>{title}</button>)}</div>
        {sourceTab === "yaml" && <><label>工作区文件<select value={yamlFile} onChange={event => {
          setSelectedYaml(event.target.value);
          const target = project?.stations.find(item => item.file === event.target.value); if (target) { setStationId(target.station); setStepNo(null); }
        }}>{Object.keys(effectiveFiles).sort().map(name => <option key={name} value={name}>{name}</option>)}</select></label>
          <textarea className="af-code-input" aria-label="工站 YAML 源码" value={effectiveFiles[yamlFile] || ""} disabled={busy || Boolean(proposal)} onChange={event => {
            setFiles(previous => ({ ...previous, [yamlFile]: event.target.value })); setPreview(null); setReplay(null);
          }} />
          <div className="af-action-row"><button disabled={busy || Boolean(proposal)} onClick={previewFiles}>预检源码</button>
            <button onClick={() => exportText(yamlFile.split("/").pop() || "station.yaml", effectiveFiles[yamlFile] || "")}>导出 YAML</button>
            <label className="af-file-button">导入 YAML<input type="file" multiple accept=".yaml" onChange={event => { const items = event.target.files; void run(() => importFiles(items)); event.target.value = ""; }} /></label>
            <button disabled={busy} onClick={() => void run(() => load(false))}>丢弃草稿并重载</button></div></>}
        {sourceTab === "scl" && <><label>生成块<select value={sclFile} onChange={event => { setSourceFile(event.target.value); setSourceLine(1); }}>{sclNames.map(name => <option key={name} value={name}>{name.split("/").pop()}</option>)}</select></label>
          <label>源码行号<input type="number" min={1} value={sourceLine} onChange={event => setSourceLine(Number(event.target.value) || 1)} /></label>
          {location && <button className="af-source-location" onClick={() => { if (location.step !== undefined) selectStep(location.step); setSourceTab("yaml"); }}>{location.yaml_file} · 行 {location.yaml_line}{location.step !== undefined ? ` · 步骤 ${location.step}` : ""}</button>}
          <pre>{view?.scl[sclFile] || "请先预检源码"}</pre>
          <button onClick={() => exportText(sclFile.split("/").pop() || "source.scl", view?.scl[sclFile] || "")}>下载 SCL</button></>}
        {sourceTab === "signals" && <><p className="af-supporting">逻辑信号 · 地址待绑定</p><ul className="af-signals">{Object.entries(project?.signals || {}).map(([name, signal]) => <li key={name}><strong>{signal.label || name}</strong><code>{name} · {signal.dir} · {signal.type}</code></li>)}</ul>
          <button onClick={() => exportText("signals.csv", view?.signals_csv || "")}>下载信号表</button></>}
        {sourceTab === "alarms" && <><p>{view?.alarms.length || 0} 条报警定义</p><pre>{JSON.stringify(view?.alarms || [], null, 2)}</pre><button onClick={() => exportText("alarms.json", JSON.stringify(view?.alarms || [], null, 2))}>下载报警表</button></>}
      </aside>}
    </div>
  </div>;
}
