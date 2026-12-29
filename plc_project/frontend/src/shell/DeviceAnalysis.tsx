import { useEffect, useMemo, useState, useRef, type ReactNode } from "react";
import {CaptureQuality} from "./CaptureQuality";
import { buildStationDesignTiming } from "./cellTimelineModel";
import {
  blueprintApi,
  type BlueprintView,
  type BlueprintStation,
  type BlueprintProject,
  type StationStep,
  type StepHandler,
  type ConditionTree,
  type CellReplay,
} from "../state/stationWorkspace";
import type { ReplayComparePayload } from "./BlueprintReplayPanel";
import {
  actionText,
  changes,
  connections,
  causeChain,
  describe,
  display,
  groups,
  labelOf,
  read,
  references,
  refsAt,
  valuesAt,
  traceKeys,
  wiring,
  readable,
  blockedContact,
  firstDivergence,
  type Frame,
  type Values,
} from "./deviceModel";
import "./device-analysis.css";

type Summary = {
  replay_id: string;
  name: string;
  hash: string;
  created_at: string;
  sampled: boolean;
  length: number;
  end: Record<string, number>;
};
type Props = {
  project: BlueprintProject;
  pid: string;
  hash: string;
  station: BlueprintStation;
  view: BlueprintView;
  candidate: boolean;
  replay: ReplayComparePayload | null;
  index: number;
  liveFrames: Frame[];
  live: boolean;
  canvasSlot?: ReactNode;
  onOpenCellProcess?: () => void;
  selectReplay: (value: ReplayComparePayload | null, index: number) => void;
  onIndex: (n: number) => void;
  onView: (patch: Partial<BlueprintView>) => void;
  onJump: (station: string, step: number) => void;
  onEdit?: (step: number) => void;
  onTuneFlowNode?: (nodeId: string) => void;
  onBack?: () => void;
};
const modes = [
  ["logic", "逻辑"],
  ["timing", "时序"],
] as const;
const labelSteps = (p: BlueprintProject, sid: string, no: number) =>
  p.stations.find((s) => s.station === sid)?.steps.find((t) => t.step === no)?.name || "第 " + no + " 步";
function historyLabel(row: Summary, p: BlueprintProject) {
  const names = Object.entries(row.end)
    .map(([sid, n]) => {
      const st = p.stations.find((s) => s.station === sid);
      return st?.role === "process" && Object.keys(row.end).length > 1
        ? ""
        : (st?.name || sid) + " · " + labelSteps(p, sid, n);
    })
    .filter(Boolean);
  return (
    (row.name || names.join(" / ") || "回放") +
    " · " +
    row.length +
    " 扫描" +
    (row.sampled ? "" : " · 旧记录") +
    " · " +
    row.replay_id.slice(0, 5)
  );
}
function transition(step: StationStep) {
  if (step.wait) return step.wait;
  if (step.after) return "延时 " + step.after;
  if (step.call) return "调用 " + step.call;
  if (step.return) return "返回调用方";
  return step.next != null ? "顺序执行" : "等待分支";
}
function route(h: StepHandler) {
  return h.goto != null
    ? "到第 " + h.goto + " 步"
    : h.call
      ? "调用 " + h.call
      : h.alarm
        ? "报警 · " + h.alarm.problem
        : h.return != null
          ? "返回 " + h.return
          : (h.do ?? []).map(actionText).join("，") || "无跳转";
}
function result(value: unknown) {
  return value == null ? "未知" : value ? "满足" : "未满足";
}
function Actions({ label, items }: { label: string; items: StationStep["do"] }) {
  if (!items?.length) return null;
  return (
    <div className="da-actions">
      <small>{label}</small>
      {items.map((a, i) => (
        <code key={i}>{actionText(a)}</code>
      ))}
    </div>
  );
}
function Gate({
  tree,
  values,
  st,
  choose,
  selected,
  not = false,
}: {
  tree: ConditionTree;
  values: Values;
  st: BlueprintStation;
  choose: (key: string) => void;
  selected: string;
  not?: boolean;
}) {
  const child = (t: ConditionTree) => (
    <Gate tree={t} values={values} st={st} choose={choose} selected={selected} />
  );
  const raw = read(tree, values);
  const value = raw == null ? null : not ? !raw : raw;
  const verdict = (
    <b className={"da-tag " + (value == null ? "" : value ? "pass" : "hold")}>{result(value)}</b>
  );
  if (tree[0] === "un" && tree[1] === "NOT")
    return <Gate tree={tree[2]} values={values} st={st} choose={choose} selected={selected} not={!not} />;
  if (tree[0] === "bin" && ["AND", "OR"].includes(tree[1]))
    return (
      <div className="da-group">
        <div className="da-between">
          <strong>
            {not ? "取反 · " : ""}
            {tree[1] === "AND" ? "全部成立" : "任一成立"} <small>{tree[1]}</small>
          </strong>
          {verdict}
        </div>
        {child(tree[2])}
        {child(tree[3])}
      </div>
    );
  const refs = references(tree, values);
  if (tree[0] === "ref")
    return (
      <button className={"da-leaf " + (selected === refs[0] ? "chosen" : "")} onClick={() => choose(refs[0])}>
        <span>
          <strong>{labelOf(st, refs[0])}</strong>
          <code>{refs[0]}</code>
        </span>
        <span>
          预期 {not ? 0 : 1}　观测 <strong>{display(raw)}</strong>
        </span>
        {verdict}
      </button>
    );
  return (
    <div className="da-compare">
      <div className="da-between">
        <code>
          {not ? "NOT " : ""}
          {describe(tree)}
        </code>
        {verdict}
      </div>
      {refs.map((r, i) => (
        <button key={i} onClick={() => choose(r)} className={selected === r ? "chosen" : ""}>
          {labelOf(st, r)} = {display(values[r])}
        </button>
      ))}
    </div>
  );
}
function Track({
  frames,
  index,
  get,
  label,
  select,
}: {
  frames: Frame[];
  index: number;
  get: (row: Frame) => unknown;
  label: string;
  select: (i: number) => void;
}) {
  const vals = frames.map(get);
  const numeric = vals.filter((v): v is number => typeof v === "number" && isFinite(v));
  const min = Math.min(...numeric, 0),
    max = Math.max(...numeric, 1);
  const y = (v: unknown) => (v == null ? null : 4 + 22 * (1 - (Number(v) - min) / (max - min)));
  const segments = changes(vals, (x) => x);
  const width = 1000 / frames.length;
  return (
    <div className="da-track">
      <span title={label}>{label}</span>
      <code>{display(vals[index])}</code>
      <div
        className="da-chart"
        role="slider"
        tabIndex={0}
        aria-label={label}
        aria-valuemin={1}
        aria-valuemax={frames.length}
        aria-valuenow={index + 1}
        onKeyDown={(e) => {
          if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
            e.preventDefault();
            select(index + (e.key === "ArrowRight" ? 1 : -1));
          }
        }}
        onClick={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          select(Math.floor(((e.clientX - box.left) / box.width) * frames.length));
        }}
      >
        <svg viewBox="0 0 1000 30" preserveAspectRatio="none" aria-hidden="true">
          {segments.map((start, k) => {
            const v = vals[start],
              end = segments[k + 1] ?? frames.length,
              x = start * width,
              cy = y(v),
              last = y(vals[start - 1]);
            if (cy == null || !isFinite(cy))
              return (
                <rect key={start} x={x} y="0" width={(end - start) * width} height="30" fill="#dce3eb" />
              );
            return (
              <path
                key={start}
                d={"M" + x + " " + (last ?? cy) + " V" + cy + " H" + end * width}
                fill="none"
                stroke="#176e71"
                strokeWidth="1.8"
                vectorEffect="non-scaling-stroke"
              />
            );
          })}
        </svg>
        <i style={{ left: ((index + 0.5) * 100) / frames.length + "%" }} />
      </div>
    </div>
  );
}

export function WaitingPaths({
  project,
  frame,
  onOpen,
  live = false,
}: {
  project: BlueprintProject;
  frame?: Frame;
  onOpen: (sid: string, n: number) => void;
  live?: boolean;
}) {
  if (!frame) return null;
  const paths = project.stations
    .map((st) => causeChain(project, st.station, frame))
    .filter((path) => path.length > 1 || path.some((n) => n.changed || n.cycle));
  const roots = paths.filter(
    (path) =>
      !paths.some(
        (other) => other.length > path.length && other.slice(1).some((n) => n.station === path[0].station),
      ),
  );
  if (!roots.length) return null;
  return (
    <aside className="da" aria-label="项目等待定位">
      {roots.map((path) => (
        <div className="da-path" key={path[0].station}>
          <small>
            {live ? "只读采样" : "回放"} #{frame.scan} · 等待链
          </small>
          {path.map((n, i) => (
            <span key={n.station}>
              {i > 0 ? " → " : ""}
              <button onClick={() => onOpen(n.station, n.step)}>
                {project.stations.find((s) => s.station === n.station)?.name} · 第 {n.step} 步{" "}
                {labelSteps(project, n.station, n.step)} ↗
              </button>
              {n.changed && " · 扫描内已更新"}
              {n.cycle && " · 相互等待"}
            </span>
          ))}
        </div>
      ))}
    </aside>
  );
}

export function DeviceAnalysis(props: Props) {
  const {
    project,
    pid,
    hash,
    station: st,
    view,
    candidate,
    replay,
    liveFrames,
    live,
    onView,
    onJump,
    onEdit,
  } = props;
  const sid = st.station,
    mode: "logic" | "timing" = view.analysisMode === "timing" ? "timing" : "logic",
    logicSubMode: "sfc" | "canvas" = view.stationLogicMode === "canvas" && props.canvasSlot ? "canvas" : "sfc";
  const [records, setRecords] = useState<Summary[]>([]);
  const [failure, fail] = useState("");
  const [pending, busy] = useState(false);
  const [selected, setSelected] = useState("");
  const [search, filter] = useState("");
  const [follow, setFollow] = useState(live && view.selected_step == null);
  const [cursor, freeze] = useState<number | null>(null);
  const [reload, refresh] = useState(0);
  const [expandedFlowIds, setExpandedFlowIds] = useState<Record<string, boolean>>({});
  const valid =
    replay?.after.spec_hash === hash && (!replay.after.project_id || replay.after.project_id === pid);
  const frames = live ? liveFrames : valid ? replay!.after.trace : ([] as Frame[]);
  const idx = live
    ? cursor == null
      ? frames.length - 1
      : frames.findIndex((f) => f.scan === cursor)
    : props.index;
  const frame = frames[idx],
    state = frame?.stations[sid],
    v = valuesAt(frame, sid);
  const entries = useMemo(() => groups(st), [st]);
  const availableKeys=useMemo(()=>traceKeys(frames,sid),[frames,sid]);
  const defaultService =
    st.role !== "process" &&
    entries.find(
      (g) => g.condition && references(st.condition_trees?.[g.condition]).some((r) => r.startsWith("Port.")),
    );
  const step =
    st.steps.find((s) => s.step === (follow ? state?.step : view.selected_step)) ??
    st.steps.find((s) => s.step === state?.step) ??
    (defaultService ? defaultService.steps[0] : undefined) ??
    st.steps.find((s) => s.step === st.initial_step) ??
    st.steps[0];
  const group = entries.find((g) => g.steps.includes(step)) ?? entries[0];
  const groupFlowNode = useMemo(() => {
    if (!group) return null;
    const fns = st.flow_nodes || [];
    return (
      fns.find((fn) =>
        group.steps.some((s) => s.step >= fn.step_range[0] && s.step <= fn.step_range[1] && s.step !== 999),
      ) || null
    );
  }, [st.flow_nodes, group]);
  const designTiming = useMemo(
    () => (group ? buildStationDesignTiming(project, st, group) : null),
    [project, st, group],
  );
  const focus = (step: number) => {
    setFollow(false);
    setSelected("");
    onView({ selected_step: step });
  };
  const available = !!frame;
  const [timingSource, setTimingSource] = useState<"design" | "replay">(available ? "replay" : "design");
  useEffect(() => {
    setTimingSource(available ? "replay" : "design");
  }, [available, sid]);
  const change = (n: number) => {
    const next = Math.max(0, Math.min(frames.length - 1, n));
    if (live) freeze(frames[next]?.scan ?? null);
    else props.onIndex(next);
  };
  const latest = useRef(0);
  const root = useRef<HTMLElement>(null);
  const [allSignals, expand] = useState(false);
  const [reference, compare] = useState<(CellReplay & { summary: Summary }) | null>(null);
  const [comparing, setComparing] = useState(false);
  const comparingSeq = useRef(0);
  async function selectReference(id: string) {
    const token = ++comparingSeq.current;
    fail("");
    compare(null);
    setComparing(false);
    if (!id) return;
    setComparing(true);
    try {
      const data = await blueprintApi<CellReplay & { summary: Summary }>(
        pid,
        "/analysis/replays/" + id + "?spec_hash=" + hash,
      );
      if (token !== comparingSeq.current) return;
      if (data.project_id !== pid || data.spec_hash !== hash) throw Error("对照版本不匹配");
      compare(data);
    } catch (e) {
      if (token === comparingSeq.current) fail(e instanceof Error ? e.message : String(e));
    } finally {
      if (token === comparingSeq.current) setComparing(false);
    }
  }
  const diff = useMemo(
    () => (reference && frames.length ? firstDivergence(frames, reference.trace, sid) : undefined),
    [frames, reference, sid],
  );
  useEffect(() => {
    const area = root.current;
    if (!area) return;
    for (const selector of [".da-flow .da-step.chosen", ".da-list [aria-pressed=true]", ".da-detail"]) {
      const el = area.querySelector<HTMLElement>(selector);
      if (!el) continue;
      if (selector === ".da-detail") {
        el.scrollTop = 0;
        continue;
      }
      const box = el.closest<HTMLElement>(".da-flow,.da-functions");
      if (!box) continue;
      const top = el.getBoundingClientRect().top - box.getBoundingClientRect().top;
      if (top < 0 || top + el.offsetHeight > box.clientHeight) box.scrollTop += top - box.clientHeight * 0.25;
      if (el.parentElement?.classList.contains("da-list"))
        el.parentElement.scrollLeft = el.offsetLeft - el.parentElement.offsetLeft;
    }
  }, [sid, step?.step, mode]);
  useEffect(() => {
    let active = true;
    setRecords([]);
    fail("");
    busy(false);
    if (!candidate && hash && !live)
      blueprintApi<Summary[] | { replays?: Summary[]; records?: Summary[] }>(
        pid,
        "/analysis/replays?spec_hash=" + hash,
      )
        .then((data) => {
          if (!active) return;
          const list = Array.isArray(data) ? data : (data?.replays ?? data?.records ?? []);
          setRecords(Array.isArray(list) ? list : []);
        })
        .catch((e) => {
          if (active) fail(e.message);
        });
    return () => {
      active = false;
      latest.current++;
    };
  }, [pid, hash, candidate, live, reload]);
  useEffect(() => {
    filter("");
    setSelected("");
    setFollow(live && view.selected_step == null);
  }, [sid, live]);
  async function load(id: string, file?: File) {
    const seq = ++latest.current;
    comparingSeq.current++;
    compare(null);
    setComparing(false);
    if (!id && !file) {
      props.selectReplay(null, 0);
      setFollow(false);
      fail("");
      return;
    }
    busy(true);
    fail("");
    try {
      let payload: CellReplay & {
        summary?: Summary;
        scenario_name?: string;
        replay_id?: string;
        scenario_sha256?: string;
      };
      if (file) {
        if (file.size > 8 * 1024 * 1024) throw Error("扫描文件超过 8 MB");
        const scans = JSON.parse(await file.text());
        if (
          !Array.isArray(scans) ||
          !scans.length ||
          scans.length > 2000 ||
          !scans.every((row) => row && typeof row === "object" && !Array.isArray(row))
        )
          throw Error("需要 1 至 2000 次扫描组成的 JSON 数组");
        const res = await blueprintApi<{ base: CellReplay; replay_id: string; scenario_sha256: string }>(
          pid,
          "/replay/compare",
          "POST",
          { base_hash: hash, candidate_hash: hash, scans, scenario_name: file.name.replace(/\.json$/i, "") },
        );
        payload = {
          ...res.base,
          project_id: pid,
          replay_id: res.replay_id,
          scenario_name: file.name.replace(/\.json$/i, ""),
          scenario_sha256: res.scenario_sha256,
        };
      } else payload = await blueprintApi(pid, "/analysis/replays/" + id + "?spec_hash=" + hash);
      if (seq !== latest.current) return;
      if (payload.project_id !== pid || payload.spec_hash !== hash || !payload.trace?.length)
        throw Error("回放版本不匹配或没有可用扫描");
      props.selectReplay(
        {
          before: payload,
          after: payload,
          scenario_name: payload.summary?.name || payload.scenario_name || "历史回放",
          scenario_sha256: payload.summary?.hash || payload.scenario_sha256,
          first_diff_scan: -1,
        },
        payload.trace.length - 1,
      );
      setSelected("");
      setFollow(true);
      if (file) refresh((x) => x + 1);
    } catch (e) {
      if (seq === latest.current)
        fail(e instanceof SyntaxError ? "扫描文件格式有误" : e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === latest.current) busy(false);
    }
  }
  if (!step || !group) {
    if (mode === "logic" && logicSubMode === "canvas" && props.canvasSlot) {
      return (
        <section className="da da-full" ref={root} aria-label="设备执行分析">
          <div className="da-bar">
            <div className="da-modes" role="group" aria-label="设备分析视图">
              {modes.map(([id, title]) => (
                <button key={id} aria-pressed={id === mode} onClick={() => onView({ analysisMode: id })}>
                  {title}
                </button>
              ))}
            </div>
            <div className="da-submodes" role="group" aria-label="逻辑视图模式">
              <button type="button" aria-pressed={false} onClick={() => onView({ stationLogicMode: "sfc" })}>
                SFC 步序
              </button>
              <button type="button" aria-pressed={true} onClick={() => onView({ stationLogicMode: "canvas" })}>
                连线画布
              </button>
            </div>
            {props.onBack && <button onClick={props.onBack}>← 返回上一步</button>}
          </div>
          <div className="da-canvas-host" aria-label="步骤连线画布">
            {props.canvasSlot}
          </div>
        </section>
      );
    }
    return <p>此工站还没有可执行步骤。</p>;
  }
  const activeStep = step;
  const activeGroup = group;
  const current = state?.step === step.step;
  const sampled = !!state?.observations;
  const linked = connections(project, st, step, frame);
  const chain = frame ? causeChain(project, sid, frame) : [];
  const inbound = frame
    ? project.stations
        .filter((s) => s.station !== sid)
        .map((s) => causeChain(project, s.station, frame))
        .filter((path) => path.some((n) => n.station === sid))
        .sort((a, b) => b.length - a.length)[0]
    : undefined;
  const path = inbound ?? chain;
  const changesAt = changes(frames, (f) => f.stations[sid]?.step);
  const prev = changesAt.filter((n) => n < idx).pop(),
    next = changesAt.find((n) => n > idx);
  const wait = step.wait && st.condition_trees?.[step.wait];
  const actual = current && state?.condition?.step === step.step ? state.condition : undefined;
  const vars = refsAt(st, step, v);
  const names = [
    ...new Set([...vars, ...(st.guards ?? []).flatMap((g) => references(st.condition_trees?.[g.if], v))]),
  ];
  const unmet = blockedContact(wait || undefined, v);
  const key = names.includes(selected) ? selected : (unmet ?? vars[0] ?? names[0] ?? "");
  const contact = unmet ? wiring(project, st, unmet) : [];
  const enteredNow = current && state?.evaluated_step != null && state.evaluated_step !== step.step;
  let enteredAt = idx;
  if (current) while (enteredAt > 0 && frames[enteredAt - 1]?.stations[sid]?.step === step.step) enteredAt--;
  const points = wiring(project, st, key);
  const analyzed = wait ? read(wait, v) : null;
  const label =
    actual && actual.expression === step.wait ? actual.observed : analyzed == null ? null : Boolean(analyzed);
  const origin = replay?.after as { summary?: Summary; replay_id?: string } | undefined;
  const replayId = origin?.summary?.replay_id || origin?.replay_id;
  const safeRecords = Array.isArray(records) ? records : [];
  const localIds = safeRecords.some((r) => r.replay_id === replayId);
  const jump = (station: string, n: number) => {
    setFollow(false);
    setSelected("");
    onJump(station, n);
  };
  const connected = (
    <div className="da-links">
      <div className="da-between">
        <h4>跨设备追踪</h4>
        <small>{linked.length} 条关联</small>
      </div>
      {!linked.length && <p className="da-note">当前步骤没有引用站间端口。</p>}
      {linked.map((l) => {
        const peer = project.stations.find((s) => s.station === l.station)!;
        return (
          <button key={l.source + l.target} className="da-link" onClick={() => jump(l.station, l.step)}>
            <span>
              {l.direction === "in" ? "来自" : "发往"} {peer.name} ·
              {
                ({ request: "请求", ack: "回执", interlock: "互锁", data: "数据" } as Record<string, string>)[
                  l.role
                ]
              }{" "}
              {available ? display(l.value) : ""}
            </span>
            <small>
              {l.active ? "当前" : "关联"} · 第 {l.step} 步 {labelSteps(project, l.station, l.step)} ↗
            </small>
            {l.reason && <small className="da-warn">{l.reason}</small>}
            <code>
              {l.source} → {l.target}
            </code>
          </button>
        );
      })}
    </div>
  );
  const predicates = (
    <>
      {step.wait && (
        <div className="da-box">
          <div className="da-between">
            <h4>放行条件</h4>
            <span className={"da-tag " + (label == null ? "" : label ? "pass" : "hold")}>
              {!available ? "设计" : current ? result(label) : "非当前步"}
            </span>
          </div>
          {!current && available && <p className="da-note">下列值仅用于对照当前采样，所选步骤未在执行。</p>}
          {wait ? (
            <Gate
              tree={wait}
              values={v}
              st={st}
              selected={key}
                choose={(ref) => {
                  setSelected(ref);
                  onView({ analysisMode: "logic" });
                }}
            />
          ) : (
            <code>{step.wait}</code>
          )}
          {step.stable_ms > 0 && actual && <small>条件成立后还需满足连续保持时间</small>}
          <details>
            <summary>查看表达式</summary>
            <code>{step.wait}</code>
          </details>
          {(step.stable || step.stable_ms > 0) && <p>连续保持　{step.stable || step.stable_ms + " ms"}</p>}
          {step.timeout_ms != null && (
            <p>
              超时 {step.timeout_ms} ms　
              {step.on_timeout?.goto != null ? (
                <button onClick={() => focus(step.on_timeout!.goto!)}>
                  转到第 {step.on_timeout.goto} 步
                </button>
              ) : step.on_timeout?.alarm ? (
                "报警 · " + step.on_timeout.alarm.problem
              ) : (
                ""
              )}
            </p>
          )}
        </div>
      )}
      {!!step.when?.length && (
        <section className="da-box">
          <h4>按优先级判定</h4>
          {step.when.map((h, i) => (
            <div key={i} className="da-branch">
              <div className="da-between">
                <code>
                  {i + 1} · {readable(st, h.if)}
                </code>
                {h.goto != null ? (
                  <button onClick={() => focus(h.goto!)}>
                    {route(h)} · {labelSteps(project, sid, h.goto)} ↗
                  </button>
                ) : (
                  <span>{route(h)}</span>
                )}
              </div>
              {mode === "logic" && st.condition_trees?.[h.if] && (
                <Gate
                  tree={st.condition_trees[h.if]}
                  values={v}
                  st={st}
                  selected={key}
                  choose={setSelected}
                />
              )}
              {h.do?.length && (h.goto != null || h.call || h.alarm) ? (
                <Actions label="分支动作" items={h.do} />
              ) : null}
            </div>
          ))}
        </section>
      )}
      {!step.wait && !step.when?.length && (
        <div className="da-box">
          <h4>转换规则</h4>
          <p>{transition(step)}</p>
        </div>
      )}
    </>
  );
  const source = (
    <section className="da-box">
      <div className="da-between">
        <h4>信号来源</h4>
        {available && key && <b className="da-tag">观测 {display(v[key])}</b>}
      </div>
      {names.length ? (
        <select aria-label="选择信号来源" value={key} onChange={(e) => setSelected(e.target.value)}>
          {names.map((k) => (
            <option key={k} value={k}>
              {labelOf(st, k)} · {k}
            </option>
          ))}
        </select>
      ) : (
        <p className="da-note">本步无条件引用</p>
      )}
      {key && (
        <div className="da-wire">
          <code>{key}</code>
          {points.length > 1 && <small>该实例的接线清单，具体状态由驱动计算。</small>}
          {points.map((p, i) => (
            <div key={p.key + p.id + i}>
              <strong>
                {p.id}　{p.location}
              </strong>
              {p.key ? (
                <>
                  {p.contract || p.key.startsWith("@") ? (
                    <div>
                      {p.contract || "报文块契约"}　<b>{p.key}</b>
                    </div>
                  ) : (
                    <div>
                      {p.signal?.dir === "Q" ? "输出" : "输入"}　<b>{p.signal?.address || "待绑"}</b> ·
                      {p.signal?.tag_name || p.key}
                    </div>
                  )}
                  <code>
                    {p.pin} · {p.key}
                  </code>
                  {p.signal?.source_file && (
                    <small>
                      {p.signal.source_file}
                      {p.signal.source_row != null ? " · 点表记录 #" + p.signal.source_row : ""}
                    </small>
                  )}
                </>
              ) : (
                <small>接口状态，无直接 IO 点</small>
              )}
            </div>
          ))}
          {!points.length && (
            <p>
              {key.startsWith("Port.")
                ? "站间端口 · 见跨设备追踪"
                : key.startsWith("Host.")
                  ? "上位机接口"
                  : key.startsWith("Param.")
                    ? "工艺参数"
                    : "逻辑变量或动态索引"}
            </p>
          )}
          {points.length > 0 && <small>显示驱动下的绑定信息。驱动状态与原始端子值分开核对。</small>}
        </div>
      )}
    </section>
  );
  const guards = (
    <details className="da-box da-guards" open={mode === "logic"}>
      <summary>
        常驻监视 · {st.guards?.length ?? 0} 项
        {step.no_guard || step.step === st.fault_step ? " · 本步豁免" : ""}
      </summary>
      {st.guards?.map((h, i) => (
        <div className="da-branch" key={i}>
          <code>{h.if}</code>
          {h.goto != null ? <button onClick={() => focus(h.goto!)}>{route(h)}</button> : <p>{route(h)}</p>}
          {st.condition_trees?.[h.if] && (
            <small>触发条件　{display(read(st.condition_trees[h.if], v))}</small>
          )}
          {h.do?.length ? <Actions items={h.do} label="触发动作" /> : null}
        </div>
      ))}
    </details>
  );
  const filtered = entries.filter((g) =>
    [g.title, g.condition, ...g.steps.flatMap((x) => [x.name, x.step])]
      .join(" ")
      .toLowerCase()
      .includes(search.trim().toLowerCase()),
  );
  const nav = (
    <aside className="da-functions">
      <div className="da-between">
        <h4>功能与分支</h4>
        <small>{entries.length}</small>
      </div>
      <input
        type="search"
        placeholder="查功能或步号"
        aria-label="查功能或步号"
        value={search}
        onChange={(e) => filter(e.target.value)}
      />
      {!filtered.length && <small className="da-no-match">未找到对应功能或步骤</small>}
      <div className="da-list">
        {filtered.map((g) => {
          const on = g.steps.some((x) => x.step === state?.step);
          return (
            <button
              key={g.entry}
              aria-pressed={g === group}
              onClick={() =>
                focus(
                  g.steps.find((x) => String(x.step) === search.trim() || x.name === search.trim())?.step ??
                    (on ? state!.step : g.entry),
                )
              }
            >
              <span>{readable(st, g.title)}</span>
              <small>
                {g.special ? "异常出口" : g.priority ? "分支 " + g.priority : "入口"} · {g.steps.length} 步{" "}
                {on ? " · 当前" : ""}
              </small>
            </button>
          );
        })}
      </div>
    </aside>
  );
  const flowCollapsed =
    Boolean(groupFlowNode && !groupFlowNode.detached) &&
    !(expandedFlowIds[groupFlowNode?.id || ""] ?? false) &&
    !group.steps.some((s) => s.step === step.step && s.step >= (groupFlowNode?.step_range[0] ?? 0) && s.step <= (groupFlowNode?.step_range[1] ?? -1) && view.selected_step != null);

  const flow = (
    <div className="da-flow">
      <div className="da-between">
        <h4>{group.title}</h4>
        <small>{group.priority ? "优先级 " + group.priority : ""}</small>
      </div>
      {groupFlowNode && (
        <div className="ft-da-banner">
          <div className="ft-da-banner__meta">
            <span className="bp-badge bp-badge--call">
              {groupFlowNode.template.includes("pick")
                ? `STD-PICK v${groupFlowNode.version}`
                : groupFlowNode.template.includes("place")
                  ? `STD-PLACE v${groupFlowNode.version}`
                  : `${groupFlowNode.template} v${groupFlowNode.version}`}
            </span>
            <strong>{groupFlowNode.label || group.title}</strong>
            <small>
              {groupFlowNode.detached
                ? "已拆解（自由步骤）"
                : `安全骨架保护 · 步 ${groupFlowNode.step_range[0]}–${groupFlowNode.step_range[1]}`}
            </small>
          </div>
          <div className="bp-chip-row">
            {!groupFlowNode.detached && (
              <button
                type="button"
                className="bp-chip-btn"
                onClick={() =>
                  setExpandedFlowIds((prev) => ({
                    ...prev,
                    [groupFlowNode.id]: flowCollapsed,
                  }))
                }
              >
                {flowCollapsed ? `展开 ${group.steps.length} 步` : "收起为复合节点"}
              </button>
            )}
            {props.onTuneFlowNode && !groupFlowNode.detached && (
              <button
                type="button"
                className="bp-chip-btn is-active"
                onClick={() => props.onTuneFlowNode?.(groupFlowNode.id)}
              >
                模板微调
              </button>
            )}
          </div>
        </div>
      )}
      {group.condition && (
        <div className="da-entry">
          <span>{readable(st, group.condition)}</span>
          <code>{group.condition}</code>
        </div>
      )}
      {!flowCollapsed && group.steps.map((s, i) => {
        const on = state?.step === s.step,
          chosen = step.step === s.step,
          linear = group.steps[i + 1]?.step === s.next && s.next != null;
        const inFlow =
          groupFlowNode &&
          s.step >= groupFlowNode.step_range[0] &&
          s.step <= groupFlowNode.step_range[1] &&
          s.step !== 999;
        const isLocked = inFlow && !groupFlowNode?.detached && (groupFlowNode?.locked_steps || []).includes(s.step);
        return (
          <div key={s.step} className="da-segment">
            <button
              className={"da-step " + (chosen ? "chosen " : "") + (on ? "executing" : "")}
              aria-pressed={chosen}
              onClick={() => focus(s.step)}
            >
              <span className="da-num">{s.step}</span>
              <span>
                <strong>
                  {readable(st, s.name)}
                  {inFlow && !groupFlowNode?.detached && (
                    <span className={`ft-lock-tag${isLocked ? " is-locked" : ""}`} style={{ marginLeft: 8 }}>
                      {isLocked ? "🔒 骨架" : "🔧 可微调"}
                    </span>
                  )}
                </strong>
                {s.do?.length ? (
                  <small title={s.do.map(actionText).join("、")}>
                    {readable(st, s.do.map(actionText).join("、"))}
                  </small>
                ) : null}
                {s.then?.length ? (
                  <small title={s.then.map(actionText).join("、")}>
                    满足后　{readable(st, s.then.map(actionText).join("、"))}
                  </small>
                ) : null}
                {s.when?.length ? <small>{s.when.length} 个优先分支</small> : null}
              </span>
              {on && <b className="da-tag">{state!.state === "fault" ? "故障" : "当前"}</b>}
            </button>
            {s.call && st.sequences?.[s.call] != null && (
              <button onClick={() => focus(st.sequences[s.call!])}>↳ 调用 {s.call}</button>
            )}
            {s.when?.map((h, j) =>
              h.goto != null ? (
                <button className="da-exit" key={j} onClick={() => focus(h.goto!)}>
                  {j + 1} · {labelSteps(project, sid, h.goto)}　↗ {h.goto}
                </button>
              ) : null,
            )}
            {(s.wait || s.after || linear) && (
              <div className="da-rule">
                <span title={s.wait}>{readable(st, s.wait || transition(s))}</span>
              </div>
            )}
            {!linear && s.next != null && !s.return && (
              <button className="da-exit" onClick={() => focus(s.next!)}>
                ↩ {labelSteps(project, sid, s.next)} · 第 {s.next} 步
              </button>
            )}
            {s.return && <span className="da-note">↩ 返回调用方</span>}
          </div>
        );
      })}
    </div>
  );
  const keys = new Set([
    ...vars.filter((k) => !k.startsWith("Port.") || !linked.length),
    ...availableKeys.filter((k) => allSignals || (!k.startsWith("Port.") && k.includes("."))),
  ]);
  const lanes = Array.from(keys);
  const stationPeers = new Set([sid, ...linked.map((l) => l.station)]);
  const visibleStations = project.stations.filter((s) => allSignals || stationPeers.has(s.station));
  const selectedSample = frame?.stations[sid];
  const commandNames = [
    ...new Set(
      frames.flatMap((row) =>
        (row.stations[sid]?.actions ?? []).map((a) => a.call + (a.index != null ? "[" + a.index + "]" : "")),
      ),
    ),
  ];
  const anyAlarm = frames.some((row) => row.stations[sid]?.alarm || row.stations[sid]?.state === "fault");
  const compared = reference?.trace[idx]?.stations[sid];
  const time = frames.reduce((t, f, i) => (i <= idx ? t + (f.dt_ms ?? 0) : t), 0);
  const tracks = (
    <section className="da-box da-timing">
      <div className="da-between">
        <h4>
          {live ? "监控采样" : "扫描时序"} · {frames.length} 帧
        </h4>
        <small>点击波形定位　灰色为未知　横轴按采样顺序</small>
      </div>
      <div className="da-between">
        <button onClick={() => expand(!allSignals)}>{allSignals ? "仅相关信号" : "展开全部信号"}</button>
        <small>波形显示扫描结束的输出值，判断条件使用本步输入。</small>
      </div>
      {!live && !candidate && safeRecords.length > 0 && (
        <div className="da-compare-row">
          <label>
            同版本对照　
            <select
              aria-label="选择对照回放"
              disabled={pending || comparing}
              value={reference?.summary.replay_id || ""}
              onChange={(e) => void selectReference(e.target.value)}
            >
              <option value="">{comparing ? "读取中…" : "选择另一份扫描记录"}</option>
              {safeRecords
                .filter((r) => r.replay_id !== replayId)
                .map((r) => (
                  <option key={r.replay_id} value={r.replay_id}>
                    {historyLabel(r, project)}
                  </option>
                ))}
            </select>
          </label>
          {diff &&
            (diff.unaligned ? (
              <span>扫描序号或采样间隔不同，无法继续对齐。</span>
            ) : diff.index != null ? (
              <button
                className="da-diff"
                onClick={() => {
                  change(diff.index!);
                  setFollow(true);
                  setSelected(diff.name!);
                }}
              >
                首次观测差异 #{frames[diff.index].scan} · {labelOf(st, diff.name!)} · 本次{" "}
                {display(diff.left)} / 对照 {display(diff.right)} ↗
              </button>
            ) : (
              <span>前 {diff.count} 次配对扫描的可比值相同</span>
            ))}
          {diff?.incomplete && <small>部分信号缺测，仅对照已知值。</small>}
          {reference && reference.trace.length !== frames.length && (
            <small>仅比较重叠的 {Math.min(frames.length, reference.trace.length)} 次扫描。</small>
          )}
        </div>
      )}
      <div className="da-axis">
        <div className="da-track da-ticks">
          <span>通道</span>
          <span>观测</span>
          <div>
            {[...new Set([0, 0.25, 0.5, 0.75, 1].map((n) => Math.round(n * (frames.length - 1))))].map(
              (i) => (
                <button key={i} onClick={() => change(i)}>
                  #{frames[i]?.scan}
                </button>
              ),
            )}
          </div>
        </div>
        {visibleStations.map((s) => (
          <Track
            key={s.station}
            label={s.name + " · 步"}
            frames={frames}
            index={idx}
            get={(f) => f.stations[s.station]?.step}
            select={change}
          />
        ))}
        {anyAlarm && (
          <Track
            label="报警或故障"
            frames={frames}
            index={idx}
            get={(f) => {
              const state = f.stations[sid];
              return state ? !!state.alarm || state.state === "fault" : null;
            }}
            select={change}
          />
        )}
        {commandNames.map((name) => (
          <Track
            key={"cmd" + name}
            label={"调用 · " + name}
            frames={frames}
            index={idx}
            get={(f) =>
              f.stations[sid]?.actions?.some(
                (a) => a.call + (a.index != null ? "[" + a.index + "]" : "") === name,
              )
            }
            select={change}
          />
        ))}
        {reference && diff && !diff.unaligned && (
          <Track
            label={"对照 · " + st.name + " · 步"}
            frames={frames}
            index={idx}
            get={(f) => reference.trace[f.scan - 1]?.stations[sid]?.step}
            select={change}
          />
        )}
        {reference && diff?.name && diff.name !== "当前步" && diff.name !== "报警" && (
          <>
            <Track
              label={"本次 · " + labelOf(st, diff.name)}
              frames={frames}
              index={idx}
              get={(f) => valuesAt(f, sid)[diff.name!]}
              select={change}
            />
            <Track
              label={"对照 · " + labelOf(st, diff.name)}
              frames={frames}
              index={idx}
              get={(f) => valuesAt(reference.trace[f.scan - 1], sid)[diff.name!]}
              select={change}
            />
          </>
        )}
        {linked.map((l) => (
          <Track
            key={l.source + l.target}
            label={
              ({ request: "请求", ack: "回执", data: "数据", interlock: "互锁" } as Record<string, string>)[
                l.role
              ] +
              " · " +
              l.label
            }
            frames={frames}
            index={idx}
            get={(f) => {
              const [id, pin] = l.source.split(".");
              return f.stations[id]?.ports?.[pin] ?? f.stations[id]?.observations?.["Port." + pin];
            }}
            select={change}
          />
        ))}
        {lanes
          .filter((k) => k !== diff?.name)
          .map((k) => (
            <Track
              key={k}
              label={k.startsWith("IO.")?(project.signals[k.slice(3)]?.label?.replace(st.name,"").replace("模拟量模拟量","模拟量")||k):labelOf(st,k)}
              frames={frames}
              index={idx}
              get={(f) =>
                f.stations[sid]?.observations?.[k] ??
                (k.startsWith("Port.") ? f.stations[sid]?.ports?.[k.slice(5)] : undefined)
              }
              select={change}
            />
          ))}
      </div>
      <div className="da-bars">
        {selectedSample?.actions?.map((a, k) => <code key={k}>发出动作 · {actionText(a)}</code>)}
        {selectedSample?.alarm && <strong>报警 · {selectedSample.alarm}</strong>}
        {reference && <small>对照步骤 · {compared?.name || "无对应采样"}</small>}
      </div>
      <h4>步骤切换</h4>
      <div className="da-events">
        {changesAt.map((i) => (
          <button
            key={i}
            onClick={() => {
              change(i);
              setFollow(true);
            }}
            aria-pressed={idx === i}
          >
            #{frames[i].scan}　{frames[i].stations[sid]?.name || "缺测"}
          </button>
        ))}
      </div>
    </section>
  );
  return (
    <section className="da da-full" ref={root} aria-label="设备执行分析">
      <div className="da-bar">
        <div className="da-modes" role="group" aria-label="设备分析视图">
          {modes.map(([id, title]) => (
            <button key={id} aria-pressed={id === mode} onClick={() => onView({ analysisMode: id })}>
              {title}
            </button>
          ))}
        </div>
        {mode === "logic" && props.canvasSlot && (
          <div className="da-submodes" role="group" aria-label="逻辑视图模式">
            <button
              type="button"
              aria-pressed={logicSubMode === "sfc"}
              onClick={() => onView({ stationLogicMode: "sfc" })}
            >
              SFC 步序
            </button>
            <button
              type="button"
              aria-pressed={logicSubMode === "canvas"}
              onClick={() => onView({ stationLogicMode: "canvas" })}
            >
              连线画布
            </button>
          </div>
        )}
        {st.role === "process" && props.onOpenCellProcess && (
          <button type="button" className="bp-chip-btn" onClick={props.onOpenCellProcess}>
            ↑ 在单元「工艺」查看整线泳道
          </button>
        )}
        {live ? (
          <span className={"da-tag " + (frames.length ? "pass" : "")}>
            {frames.length ? "已核验 · 只读采样" : "未核验 · 仅显示设计"}
          </span>
        ) : (
          <>
            <select
              className="da-history"
              aria-label="分析数据来源"
              disabled={pending || candidate}
              value={valid ? (localIds ? replayId : "loaded") : ""}
              onChange={(e) => void load(e.target.value)}
            >
              <option value="">{candidate ? "草案 · 静态分析" : "设计规格"}</option>
              {valid && !localIds && <option value="loaded">{replay?.scenario_name || "当前回放"}</option>}
              {safeRecords.map((r) => (
                <option key={r.replay_id} value={r.replay_id}>
                  {historyLabel(r, project)}
                </option>
              ))}
            </select>
            {!candidate && (
              <label className="da-import">
                {pending ? "载入中…" : "导入扫描"}
                <input
                  type="file"
                  accept=".json"
                  disabled={pending}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (file) void load("", file);
                  }}
                />
              </label>
            )}
          </>
        )}
        {props.onBack && <button onClick={props.onBack}>← 返回上一步</button>}
      </div>
      {failure && (
        <p role="alert" className="da-warn">
          {failure}
        </p>
      )}
      {available && (
        <>
          <div className="da-player">
            <b>
              {live ? "采样" : "回放"} #{frame.scan}
            </b>
            <small>{time ? time + " ms" : ""}</small>
            <button disabled={idx === 0} aria-label="上一次扫描" onClick={() => change(idx - 1)}>
              ‹
            </button>
            <input
              aria-label="分析扫描位置"
              type="range"
              min={0}
              max={frames.length - 1}
              value={idx}
              onChange={(e) => change(+e.target.value)}
            />
            <button
              disabled={idx >= frames.length - 1}
              aria-label="下一次扫描"
              onClick={() => change(idx + 1)}
            >
              ›
            </button>
            <button disabled={prev == null} onClick={() => change(prev!)}>
              上个切换
            </button>
            <button disabled={next == null} onClick={() => change(next!)}>
              下个切换
            </button>
            <button
              onClick={() => {
                if (live) freeze(null);
                else change(frames.length - 1);
                setFollow(true);
              }}
            >
              {live ? "最新" : "末帧"}
            </button>
            <button aria-pressed={follow} onClick={() => setFollow(!follow)}>
              跟随步骤
            </button>
          </div>
          {!sampled && (
            <p className="da-note">
              此记录没有逐点采样，只能查看已保存的步骤与条件结果。导入原始扫描文件可重新回放。
            </p>
          )}
          {(path.length > 1 || path.some((x) => x.changed)) && (
            <div className="da-path">
              <small>等待链</small>
              {path.map((item, i) => (
                <span key={item.station}>
                  {i > 0 ? " → " : ""}
                  <button onClick={() => jump(item.station, item.step)}>
                    {project.stations.find((s) => s.station === item.station)?.name} · {item.step}
                  </button>
                  {item.cycle && " ↩ 相互等待，需核对时序"}
                  {item.changed && " · 提供方已在本次扫描稍后更新"}
                </span>
              ))}
            </div>
          )}
        </>
      )}
      {live && cursor != null && idx < 0 && (
        <button onClick={() => freeze(null)}>采样已过期 · 返回最新</button>
      )}
      {!live&&<CaptureQuality frame={frame} onJump={n=>{change(n-1);setFollow(true)}}/>}
      {mode === "logic" && logicSubMode === "canvas" && props.canvasSlot ? (
        <div className="da-canvas-host" aria-label="步骤连线画布">
          {props.canvasSlot}
        </div>
      ) : (
        <>
          <div className="da-title">
            <strong>
              {st.name}　<span>第 {activeStep.step} 步</span>　{readable(st, activeStep.name)}
            </strong>
            {available && (
              <b className={"da-tag " + (state?.alarm ? "alarm" : current && label === false ? "hold" : "")}>
                {state?.alarm ||
                  (!state
                    ? "缺测"
                    : !current
                      ? "当前在第 " + state.step + " 步"
                      : state.state === "idle"
                        ? "待命"
                        : enteredNow
                          ? "刚进入"
                          : activeStep.wait && label === false
                            ? "等待中"
                            : activeStep.wait && label == null
                              ? "未知"
                              : "当前步骤")}
              </b>
            )}
            {onEdit && (
              <button
                onClick={() => {
                  setFollow(false);
                  onEdit(activeStep.step);
                }}
              >
                编辑步骤
              </button>
            )}
          </div>
          {current && !enteredNow && !state?.alarm && label === false && unmet && !unmet.startsWith("Port.") && (
            <div className="da-reason">
              <strong>
                {labelOf(st, unmet)} · 预期 {v[unmet] ? 0 : 1}，观测 {display(v[unmet])}
              </strong>
              {contact.length === 1 && (
                <span>
                  {contact[0].id}　{contact[0].contract ? `${contact[0].contract} (${contact[0].key})` : contact[0].signal?.address}
                </span>
              )}
              <small>
                本步自 #{frames[enteredAt].scan} 起{live ? "持续被观测" : "保持至此"}
              </small>
              <button
                onClick={() => {
                  setSelected(unmet);
                  onView({ analysisMode: "logic", stationLogicMode: "sfc" });
                }}
              >
                查看依据 ↗
              </button>
            </div>
          )}
          {enteredNow && (
            <p className="da-note">
              本次扫描从第 {state.evaluated_step} 步转入，显示本帧输入供对照。下一次扫描才执行本步。
            </p>
          )}
          {state?.alarm && !current && <p className="da-warn">当前报警　{state.alarm}</p>}
          {st.reserved && <p className="da-warn">此位置已预留，尚未接入调度。</p>}
          {mode === "timing" && (
            <>
              <div className="da-timing-head">
                <div className="da-submodes" role="group" aria-label="工位时序来源">
                  <button
                    type="button"
                    aria-pressed={!available || timingSource === "design"}
                    onClick={() => setTimingSource("design")}
                  >
                    设计态预期时序
                  </button>
                  <button
                    type="button"
                    disabled={!available}
                    aria-pressed={available && timingSource === "replay"}
                    onClick={() => available && setTimingSource("replay")}
                  >
                    {available ? `${live ? "实时采样" : "实测回放"} (${frames.length})` : "实测回放（暂无）"}
                  </button>
                </div>
                {designTiming && (!available || timingSource === "design") && (
                  <small>
                    分支「{designTiming.branchTitle}」· 预计 {designTiming.totalMs} ms · 涉及{" "}
                    {designTiming.tracks.length} 路信号
                  </small>
                )}
              </div>
              {(!available || timingSource === "design") && designTiming ? (
                <>
                  {entries.length > 1 && (
                    <div className="da-timing-branches">
                      <small>切换分支：</small>
                      {entries.map((g) => (
                        <button
                          key={g.entry}
                          type="button"
                          aria-pressed={g.entry === activeGroup.entry}
                          onClick={() => focus(g.entry)}
                        >
                          {readable(st, g.title)} ({g.steps.length}步)
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="da-design-timing" aria-label="设计态步序与数字量时序图">
                    <div className="da-dt-grid">
                      <div className="da-dt-row">
                        <div className="da-dt-row__label">
                          <strong>步序进度</strong>
                          <code>总计 {designTiming.totalMs} ms</code>
                        </div>
                        <div className="da-dt-row__wave" style={{ display: "flex", alignItems: "center", padding: "4px 6px", gap: 4 }}>
                          {designTiming.steps.map((s) => {
                            const widthPct = Math.max(8, (s.nominalMs / Math.max(1, designTiming.totalMs)) * 100);
                            const isChosen = s.step === activeStep.step;
                            return (
                              <button
                                key={s.step}
                                type="button"
                                aria-pressed={isChosen}
                                className={isChosen ? "chosen" : undefined}
                                style={{
                                  flex: `${widthPct} 1 0`,
                                  padding: "4px 6px",
                                  textAlign: "left",
                                  borderColor: s.isZoneOccupied ? "#dc2626" : undefined,
                                  background: isChosen ? "#eff6ff" : s.isZoneOccupied ? "#fef2f2" : "#ffffff",
                                }}
                                onClick={() => focus(s.step)}
                                title={`${s.step} · ${s.readableName} | 预计 ${s.nominalMs}ms${s.timeoutMs ? ` | 超时 ${s.timeoutMs}ms` : ""}`}
                              >
                                <strong style={{ display: "block", fontSize: 12 }}>
                                  {s.step} · {s.readableName}
                                </strong>
                                <small style={{ fontSize: 11 }}>
                                  {s.nominalMs}ms{s.timeoutMs ? ` / ${s.timeoutMs}ms` : ""}
                                </small>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                      {!designTiming.tracks.length ? (
                        <div style={{ padding: "12px 14px" }}>
                          <small>该分支暂无 Port.* 或设备 IO 信号跳变。</small>
                        </div>
                      ) : (
                        designTiming.tracks.map((track) => {
                          const total = Math.max(1, designTiming.totalMs);
                          const pathPoints: string[] = [];
                          track.segments.forEach((seg, idx) => {
                            const x1 = (seg.startMs / total) * 1000;
                            const x2 = (seg.endMs / total) * 1000;
                            const y =
                              seg.state === "high"
                                ? 6
                                : seg.state === "active"
                                  ? 10
                                  : seg.state === "wait"
                                    ? 18
                                    : 28;
                            if (idx === 0) pathPoints.push(`M ${x1} ${y}`);
                            else pathPoints.push(`V ${y}`);
                            pathPoints.push(`H ${x2}`);
                          });
                          return (
                            <div key={track.key} className="da-dt-row">
                              <div className="da-dt-row__label">
                                <span title={track.label}>{track.label}</span>
                                <code>{track.key}</code>
                              </div>
                              <div className="da-dt-row__wave">
                                <svg viewBox="0 0 1000 34" preserveAspectRatio="none" width="100%" height="36">
                                  {designTiming.steps.map((s) => {
                                    const sx = (s.startMs / total) * 1000;
                                    const sw = (s.nominalMs / total) * 1000;
                                    return (
                                      <rect
                                        key={s.step}
                                        x={sx}
                                        y={0}
                                        width={sw}
                                        height={34}
                                        fill={s.step === activeStep.step ? "rgba(29, 78, 216, 0.08)" : "transparent"}
                                        stroke="#eef2f6"
                                        strokeWidth="1"
                                        style={{ cursor: "pointer" }}
                                        onClick={() => focus(s.step)}
                                      />
                                    );
                                  })}
                                  {pathPoints.length > 0 && (
                                    <path
                                      d={pathPoints.join(" ")}
                                      fill="none"
                                      stroke={track.kind === "port_out" ? "#1d4ed8" : track.kind === "port_in" ? "#0f766e" : "#4b5563"}
                                      strokeWidth="2"
                                      vectorEffect="non-scaling-stroke"
                                    />
                                  )}
                                </svg>
                              </div>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </div>
                </>
              ) : (
                tracks
              )}
              <div className="da-grid split">
                <div>{predicates}</div>
                {connected}
              </div>
            </>
          )}
          {mode === "logic" && (
            <div className="da-grid logic">
              {nav}
              {flow}
              <div className="da-detail">
                <div className="da-box da-step-card-summary">
                  <div className="da-between">
                    <h4>步 {activeStep.step} 动作与依据</h4>
                    {activeStep.next != null ? (
                      <button type="button" onClick={() => focus(activeStep.next!)}>
                        下一步 · {labelSteps(project, sid, activeStep.next)} ↗
                      </button>
                    ) : activeStep.return ? (
                      <small>↩ 返回调用方</small>
                    ) : null}
                  </div>
                  <Actions label="进入时执行" items={activeStep.do} />
                  <Actions label="满足后执行" items={activeStep.then} />
                  {activeStep.requirement && <p className="da-note">依据 · {activeStep.requirement}</p>}
                  {activeStep.call && st.sequences?.[activeStep.call] != null && (
                    <button type="button" onClick={() => focus(st.sequences[activeStep.call!])}>
                      调用 {activeStep.call}
                    </button>
                  )}
                </div>
                {predicates}
                {source}
                {points.length === 1 && (
                  <div className="da-point">
                    {points[0].id}　{points[0].contract ? `${points[0].contract} (${points[0].key})` : points[0].signal?.address || points[0].location}
                  </div>
                )}
                {connected}
                {guards}
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
