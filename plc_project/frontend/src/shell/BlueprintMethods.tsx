import { useEffect, useState } from "react";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";
import "./blueprint-methods.css";

type Sensor = boolean | null;
type Sample = { label: string; a: Sensor; b: Sensor; duration_ms: number };
type Outcome = {
  first_ms: { either: number | null; both: number | null; mismatch: number | null };
  divergence_ms: number | null;
  intervals: (Sample & { either: Sensor; both: Sensor; mismatch: Sensor; end_ms: number })[];
};
type Target = {
  station: string;
  step: number;
  name: string;
  caption: string;
  instance?: number;
  inputs: string[];
  expression: string;
  stable_ms: number;
  mismatch_ms: number | null;
  rule: "either" | "both";
  cases: (Sample & Outcome)[];
  experiment: Outcome;
};
type MethodDraft = {
  draft_id: string;
  digest: string;
  definition: {
    title: string;
    scope: string;
    version: number;
    author: string;
    diagnosis: string;
    binding: { rule: string; station: string; step: number; instance?: number | null };
  };
  outcome: Outcome;
};

export type MethodPinRef = {
  sha256: string;
  version: number;
  scope: string;
  id: string;
};

export type UnlockedMethodEntry = {
  ref?: MethodPinRef;
  id?: string;
  version?: number;
  scope?: string;
  sha256?: string;
  title?: string;
  definition?: {
    title?: string;
    diagnosis?: string;
    question?: string;
    scope?: string;
    check?: string;
  };
};

type TraceBlock = {
  label: string;
  source?: string;
  events: { kind: string; task: string; request: string; instance: string; point?: string }[];
  accepted: number[];
  blocked: { index: number; reason: string }[];
  pending: boolean;
};

export type MethodReview = {
  drafts?: MethodDraft[];
  locked: boolean;
  available?: MethodPinRef[];
  pinned?: MethodPinRef[];
  unlocked_new?: UnlockedMethodEntry[];
  project_traces?: TraceBlock[];
  project_task_events?: TraceBlock[] | { traces?: TraceBlock[]; events?: TraceBlock["events"]; accepted?: number[]; blocked?: TraceBlock["blocked"]; pending?: boolean; label?: string };
  methods: {
    ref: MethodPinRef;
    definition: { title: string; diagnosis: string; question: string; scope: string; check: string };
    targets?: Target[];
    saved_experiment?: Outcome;
    instances?: {
      name: string;
      station: string;
      device: string;
      device_id: string;
      location: string;
      signals: string[];
    }[];
    traces?: TraceBlock[];
    project_traces?: TraceBlock[];
    project_task_events?: TraceBlock[] | { traces?: TraceBlock[]; events?: TraceBlock["events"]; accepted?: number[]; blocked?: TraceBlock["blocked"]; pending?: boolean; label?: string };
  }[];
};

const stateText = (value: Sensor) => (value === null ? "缺测" : value ? "1" : "0");
const outcome = (value: Sensor) => (value === null ? "未知" : value ? "满足" : "等待");
const time = (value: number | null) => (value === null ? "未发生" : value + " ms");

/** 提取当前项目可管理（含新批准未锁定与已锁定）的项目级私有方法。 */
export function collectProjectManagedMethods(report: MethodReview): {
  unlocked: { id: string; version: number; scope: string; sha256: string; title: string; isUnlockedNew: boolean }[];
  projectScoped: { id: string; version: number; scope: string; sha256: string; title: string; isUnlockedNew: boolean }[];
  expectedPins: MethodPinRef[];
} {
  const lockedKeys = new Set(
    (report.pinned ?? report.methods.map((m) => m.ref))
      .filter((r) => Boolean(r?.id))
      .map((r) => `${r.scope}:${r.id}:v${r.version}:${r.sha256}`),
  );
  const byKey = new Map<
    string,
    { id: string; version: number; scope: string; sha256: string; title: string; isUnlockedNew: boolean }
  >();

  for (const raw of report.unlocked_new || []) {
    const ref = raw.ref ?? {
      id: raw.id || "",
      version: raw.version ?? 1,
      scope: raw.scope || "project",
      sha256: raw.sha256 || "",
    };
    if (!ref.id) continue;
    const key = `${ref.scope}:${ref.id}`;
    byKey.set(key, {
      ...ref,
      title: raw.definition?.title || raw.title || ref.id,
      isUnlockedNew: true,
    });
  }

  for (const ref of report.available || []) {
    if (!ref?.id) continue;
    const fullKey = `${ref.scope}:${ref.id}:v${ref.version}:${ref.sha256}`;
    const isNew = !lockedKeys.has(fullKey);
    if (isNew || ref.scope === "project") {
      const key = `${ref.scope}:${ref.id}`;
      const prev = byKey.get(key);
      const matchedMethod = report.methods.find((m) => m.ref.id === ref.id && m.ref.scope === ref.scope);
      byKey.set(key, {
        ...ref,
        title: prev?.title || matchedMethod?.definition.title || ref.id,
        isUnlockedNew: prev?.isUnlockedNew || isNew,
      });
    }
  }

  for (const m of report.methods) {
    if (m.ref.scope !== "project") continue;
    const key = `${m.ref.scope}:${m.ref.id}`;
    if (!byKey.has(key)) {
      byKey.set(key, {
        ...m.ref,
        title: m.definition.title || m.ref.id,
        isUnlockedNew: !report.locked,
      });
    }
  }

  const all = [...byKey.values()];
  const unlocked = all.filter((m) => m.isUnlockedNew);
  const projectScoped = all.filter((m) => m.scope === "project");
  const expectedPins: MethodPinRef[] = report.available?.length
    ? report.available
    : [
        ...report.methods
          .map((m) => m.ref)
          .filter((r) => !unlocked.some((u) => u.scope === r.scope && u.id === r.id)),
        ...unlocked.map(({ id, version, scope, sha256 }) => ({ id, version, scope, sha256 })),
      ];

  return { unlocked, projectScoped, expectedPins };
}

function normalizeTraceBlocks(
  raw: MethodReview["project_task_events"] | MethodReview["project_traces"],
): TraceBlock[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw;
  if (Array.isArray(raw.traces)) return raw.traces;
  if (Array.isArray(raw.events)) {
    return [
      {
        label: raw.label || "当前工程任务续作评估",
        source: "project",
        events: raw.events,
        accepted: raw.accepted || [],
        blocked: raw.blocked || [],
        pending: Boolean(raw.pending),
      },
    ];
  }
  return [];
}

function InputState({ value, label, change }: { value: Sensor; label: string; change: (v: Sensor) => void }) {
  return (
    <label>
      {label}
      <select
        value={stateText(value)}
        onChange={(event) => {
          const v = event.target.value;
          change(v === "缺测" ? null : v === "1");
        }}
      >
        <option>0</option>
        <option>1</option>
        <option>缺测</option>
      </select>
    </label>
  );
}

export function PredicateComparison({ target }: { target: Target }) {
  const either = target.rule === "either";
  const event = target.experiment;
  return (
    <div className="bp-feedback">
      <p>
        当前步骤按<strong>{either ? "任一路断开" : "两路均断开"}</strong>判断，连续确认 {target.stable_ms}{" "}
        ms。
        {target.mismatch_ms == null
          ? "未配置可识别的不一致报警延时。"
          : `双路不一致持续 ${target.mismatch_ms} ms 才触发报警条件。`}
      </p>
      <div className="bp-table-wrap">
        <table className="bp-data-table">
          <thead>
            <tr>
              <th>独立场景</th>
              <th>A / B</th>
              <th>持续</th>
              <th>任一路断开{either && " · 当前"}</th>
              <th>两路均断开{!either && " · 当前"}</th>
              <th>首次分歧</th>
            </tr>
          </thead>
          <tbody>
            {target.cases.map((item, i) => (
              <tr key={i} className={item.divergence_ms !== null ? "bp-difference" : ""}>
                <td>{item.label}</td>
                <td>
                  {stateText(item.a)} / {stateText(item.b)}
                </td>
                <td>{item.duration_ms} ms</td>
                <td>{outcome(item.intervals[0].either)}</td>
                <td>{outcome(item.intervals[0].both)}</td>
                <td>{time(item.divergence_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div role="status" className="bp-feedback-result">
        <strong>当前试验</strong>
        <span>首次分歧　{time(event.divergence_ms)}</span>
        <span>任一路断开　{time(event.first_ms.either)}</span>
        <span>两路均断开　{time(event.first_ms.both)}</span>
        <span>不一致报警　{target.mismatch_ms == null ? "无设定" : time(event.first_ms.mismatch)}</span>
        {event.intervals.some((row) => row.either === null) && (
          <strong>存在缺测，判断未知，连续计时中断。</strong>
        )}
      </div>
    </div>
  );
}

function PrivateMethod({
  project,
  target,
  samples,
  history,
  onApproved,
}: {
  project: BlueprintRecord;
  target: Target;
  samples: Sample[];
  history: MethodDraft[];
  onApproved: () => void;
}) {
  type Draft = MethodDraft;
  const [draft, setDraft] = useState<Draft>(),
    [busy, setBusy] = useState(false),
    [error, fail] = useState(""),
    [approved, finish] = useState(false);
  async function preview(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    fail("");
    finish(false);
    try {
      setDraft(
        await blueprintApi<Draft>(project.project_id, "/methods/drafts", "POST", {
          spec_hash: project.spec_hash,
          station: target.station,
          step: target.step,
          instance: target.instance,
          title: form.get("title"),
          reason: form.get("reason"),
          author: form.get("author"),
          samples,
        }),
      );
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  async function approve() {
    if (!draft) return;
    setBusy(true);
    fail("");
    try {
      await blueprintApi(project.project_id, "/methods/approve", "POST", {
        spec_hash: project.spec_hash,
        draft_id: draft.draft_id,
        digest: draft.digest,
        confirm: true,
      });
      finish(true);
      onApproved();
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className="bp-card">
      <summary>将本次反例保存为项目方法</summary>
      {!approved &&
        history.map((item) => (
          <button
            key={item.draft_id}
            type="button"
            disabled={busy}
            onClick={() => {
              setDraft(item);
              fail("");
            }}
          >
            继续审查 · {item.definition.title} · {item.digest.slice(0, 8)}
          </button>
        ))}
      <p>仅在本项目中保存。先核对来源、判断依据和首次分歧，再批准入库。旧版本继续使用原有规则。</p>
      <form
        onSubmit={preview}
        onChange={() => {
          setDraft(undefined);
          finish(false);
        }}
        className="bp-method-filters"
      >
        <label>
          方法名称
          <input required maxLength={100} name="title" disabled={busy} defaultValue={target.caption} />
        </label>
        <label>
          记录人
          <input required maxLength={80} name="author" disabled={busy} />
        </label>
        <label>
          判断依据
          <input required maxLength={500} name="reason" disabled={busy} />
        </label>
        <button disabled={busy} type="submit">
          保存反例草案
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {draft && (
        <div>
          <strong>
            {draft.definition.title} · v{draft.definition.version} · {draft.definition.scope}
          </strong>
          <p>
            {draft.definition.author} · {draft.definition.diagnosis}
          </p>
          {draft.outcome.intervals.map((interval, i) => (
            <p key={i}>
              区间 {i + 1} · A {stateText(interval.a)} · B {stateText(interval.b)} · {interval.duration_ms} ms
            </p>
          ))}
          <p>
            本版判据　{draft.definition.binding.rule === "both" ? "两路均断开" : "任一路断开"}　首次分歧{" "}
            {time(draft.outcome.divergence_ms)}　指纹 {draft.digest.slice(0, 12)}
          </p>
          {!approved ? (
            <button type="button" disabled={busy} onClick={() => void approve()}>
              确认批准为项目私有方法
            </button>
          ) : (
            <p role="status">已入库，并已在上方「项目私有方法管理」列出，可直接锁定到当前工程版本或归档移除。</p>
          )}
        </div>
      )}
    </details>
  );
}

export function ProjectMethodsManager({
  report,
  archivingId,
  onPin,
  onArchive,
}: {
  report: MethodReview;
  archivingId: string;
  onPin?: (expected: unknown[]) => void;
  onArchive: (methodId: string) => void;
}) {
  const managed = collectProjectManagedMethods(report);
  if (!managed.unlocked.length && !managed.projectScoped.length) return null;
  return (
    <section className="bp-card" aria-label="项目私有方法与未锁定变更">
      <div className="bp-split-line">
        <strong>项目私有方法管理（{managed.projectScoped.length || managed.unlocked.length} 项）</strong>
        {managed.unlocked.length > 0 && (
          <button
            type="button"
            className="bp-primary"
            disabled={!onPin}
            title={onPin ? "生成锁定方法版本的提案" : "存在待处理草案时请先应用或关闭后再锁定"}
            onClick={() => onPin?.(managed.expectedPins)}
          >
            锁定到当前工程版本
          </button>
        )}
      </div>
      {managed.unlocked.length > 0 && (
        <p className="da-warn">
          检测到 {managed.unlocked.length} 项新批准或版本变更的工程方法尚未锁定到当前版本。可直接锁定或归档移除（避免阻断发布）。
        </p>
      )}
      {(managed.unlocked.length > 0 ? managed.unlocked : managed.projectScoped).map((m) => (
        <div
          key={`${m.scope}:${m.id}:v${m.version}`}
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 8,
            flexWrap: "wrap",
            padding: "6px 0",
            borderTop: "1px solid var(--bp-line, #d8e2e9)",
          }}
        >
          <div>
            <strong>{m.title}</strong> · <code>{m.id}</code> v{m.version} ·{" "}
            <code>{m.sha256.slice(0, 12)}</code>{" "}
            <span className="bp-badge">{m.isUnlockedNew ? "未锁定 (unlocked_new)" : "项目方法"}</span>
          </div>
          {m.scope === "project" && (
            <button
              type="button"
              disabled={archivingId === m.id}
              onClick={() => onArchive(m.id)}
            >
              {archivingId === m.id ? "归档中…" : "归档移除"}
            </button>
          )}
        </div>
      ))}
    </section>
  );
}

export function BlueprintMethods({
  project,
  onLocate,
  onPin,
}: {
  project: BlueprintRecord;
  onLocate: (station: string, step: number) => void;
  onPin?: (expected: unknown[]) => void;
}) {
  const [inputs, setInputs] = useState<Sample[]>([{ label: "区间", a: false, b: true, duration_ms: 500 }]);
  const [report, setReport] = useState<MethodReview | null>(null);
  const [error, setError] = useState("");
  const [index, setIndex] = useState(0);
  const [targetIndex, setTargetIndex] = useState(0);
  const [retry, setRetry] = useState(0);
  const [archivingId, setArchivingId] = useState("");
  const [actionMsg, setActionMsg] = useState("");

  useEffect(() => {
    let ignore = false;
    setReport(null);
    setError("");
    blueprintApi<MethodReview>(project.project_id, "/methods/review", "POST", {
      spec_hash: project.spec_hash,
      samples: inputs,
    })
      .then((data) => {
        if (!ignore) {
          setReport(data);
          if (index >= data.methods.length) setIndex(0);
        }
      })
      .catch((err) => {
        if (!ignore) setError(String(err.message || err));
      });
    return () => {
      ignore = true;
    };
  }, [project.project_id, project.spec_hash, inputs, retry]);

  async function archiveMethod(methodId: string) {
    if (!methodId || archivingId) return;
    setArchivingId(methodId);
    setError("");
    setActionMsg("");
    try {
      await blueprintApi(project.project_id, `/methods/${encodeURIComponent(methodId)}`, "DELETE");
      setActionMsg(`已归档移除项目方法 ${methodId}`);
      setIndex(0);
      setTargetIndex(0);
      setRetry((n) => n + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setArchivingId("");
    }
  }

  const item = report?.methods[index];
  const selected = item?.targets?.[targetIndex];
  const projectStationIds = new Set((project.project?.stations || []).map((s) => s.station));
  const activeStations = (project.project?.stations || []).filter((s) => !s.reserved);

  const projectDerivedTraces = item
    ? [
        ...normalizeTraceBlocks(item.project_traces),
        ...normalizeTraceBlocks(item.project_task_events),
        ...normalizeTraceBlocks(report?.project_traces),
        ...normalizeTraceBlocks(report?.project_task_events),
      ]
    : [];

  return (
    <section aria-label="工程方法核对" className="bp-methods">
      <div className="bp-split-line">
        <h2>工程方法核对</h2>
        <span className="bp-mono-tag">已保存版本 {project.spec_hash.slice(0, 12)}</span>
      </div>
      {error && (
        <p role="alert">
          {error}{" "}
          <button type="button" onClick={() => setRetry((n) => n + 1)}>
            重新读取
          </button>
        </p>
      )}
      {actionMsg && <p role="status">{actionMsg}</p>}
      {!report && !error && <p>核对方法与工位…</p>}

      {report && (
        <ProjectMethodsManager
          report={report}
          archivingId={archivingId}
          onPin={onPin}
          onArchive={(methodId) => void archiveMethod(methodId)}
        />
      )}

      {report && item && (
        <>
          <div className="bp-method-filters">
            <label>
              工程方法{" "}
              <select
                value={index}
                onChange={(e) => {
                  setIndex(Number(e.target.value));
                  setTargetIndex(0);
                }}
              >
                {report.methods.map((m, i) => (
                  <option key={i} value={i}>
                    {m.definition.title} · v{m.ref.version}
                  </option>
                ))}
              </select>
            </label>
            <span className="bp-pill" title={item.ref.sha256}>
              {report.locked ? "版本已锁定" : "旧工程 · 仅预览当前方法"}
            </span>
          </div>
          <p>
            {item.definition.scope}。{item.definition.question}
          </p>
        </>
      )}
      {(selected || (!report && !error && index === 0)) && (
        <div className="bp-method-input">
          {inputs.map((sample, n) => {
            const change = (patch: Partial<Sample>) =>
              setInputs((old) => old.map((s, i) => (i === n ? { ...s, ...patch } : s)));
            return (
              <div key={n} className="bp-interval">
                <b>区间 {n + 1}</b>
                <InputState label="信号 A" value={sample.a} change={(a) => change({ a })} />
                <InputState label="信号 B" value={sample.b} change={(b) => change({ b })} />
                <label>
                  持续时间
                  <input
                    aria-label={`区间 ${n + 1} 持续毫秒`}
                    type="number"
                    min="1"
                    max="86400000"
                    defaultValue={sample.duration_ms}
                    key={inputs.length}
                    onBlur={(e) => {
                      const val = e.target.valueAsNumber;
                      if (!Number.isInteger(val) || val < 1 || val > 86400000)
                        e.target.value = String(sample.duration_ms);
                      else if (val !== sample.duration_ms) change({ duration_ms: val });
                    }}
                  />{" "}
                  ms
                </label>
                {inputs.length > 1 && (
                  <button type="button" onClick={() => setInputs((old) => old.filter((_, i) => i !== n))}>
                    移除此段
                  </button>
                )}
              </div>
            );
          })}
          <button
            type="button"
            disabled={inputs.length >= 12}
            onClick={() =>
              setInputs((old) => [...old, { label: "区间", a: false, b: false, duration_ms: 500 }])
            }
          >
            追加连续区间
          </button>
        </div>
      )}
      {report && item && (
        <>
          {item.definition.check === "resource_recovery/1" ? (
            <p>资源与恢复方法已锁定。可在「资源与恢复」中选择本版回放，按原声明复核。</p>
          ) : item.instances ? (
            <div className="bp-table-wrap">
              <table className="bp-data-table">
                <thead>
                  <tr>
                    <th>工位</th>
                    <th>元件</th>
                    <th>编号</th>
                    <th>安装位置</th>
                    <th>信号</th>
                  </tr>
                </thead>
                <tbody>
                  {item.instances.map((row) => (
                    <tr key={row.station + ":" + row.device}>
                      <td>
                        {row.name}（{row.station}）
                      </td>
                      <td>{row.device}</td>
                      <td>{row.device_id || "待核实"}</td>
                      <td>{row.location || "待核实"}</td>
                      <td>{row.signals.join("、") || "无直连点位"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : item.traces || projectDerivedTraces.length > 0 ? (
            <>
              {projectDerivedTraces.length > 0 && (
                <section className="bp-card" aria-label="基于当前工程的任务续作评估">
                  <strong>基于当前工程工站的任务续作评估</strong>
                  {projectDerivedTraces.map((trace, i) => (
                    <details key={`proj-trace-${i}`} open>
                      <summary>
                        {trace.label}　·　允许续作 {trace.accepted.length} 次　·　拦截 {trace.blocked.length} 条
                        {trace.pending && "　·　仍有未完成请求"}
                      </summary>
                      <ol>
                        {trace.events.map((event, n) => {
                          const stationLabel =
                            project.project?.stations?.find((s) => s.station === event.instance)?.name ||
                            event.instance;
                          const stepNum = event.point ? Number(event.point) : NaN;
                          return (
                            <li key={n}>
                              {
                                (
                                  { pause: "中断", ack: "回执", resume: "续作", cancel: "取消" } as Record<
                                    string,
                                    string
                                  >
                                )[event.kind] || event.kind
                              }
                              　任务 {event.task} / 请求 {event.request} / {stationLabel}（{event.instance}）{" "}
                              {event.point ? `第 ${event.point} 步` : ""}
                              <strong>　{trace.blocked.find((b) => b.index === n + 1)?.reason || "已接受"}</strong>
                              {Number.isFinite(stepNum) && projectStationIds.has(event.instance) && (
                                <button
                                  type="button"
                                  style={{ marginLeft: 8 }}
                                  onClick={() => onLocate(event.instance, stepNum)}
                                >
                                  定位 ↗
                                </button>
                              )}
                            </li>
                          );
                        })}
                      </ol>
                    </details>
                  ))}
                </section>
              )}
              {(item.traces || []).map((trace, i) => {
                const isProjectTrace =
                  trace.source === "project" ||
                  trace.events.some((ev) => projectStationIds.has(ev.instance));
                return (
                  <details key={i} open={isProjectTrace}>
                    <summary>
                      {isProjectTrace ? "当前工程评估 · " : "方法库参考示例 · "}
                      {trace.label}　·　允许续作 {trace.accepted.length} 次　·　拦截 {trace.blocked.length} 条
                      {trace.pending && "　·　仍有未完成请求"}
                    </summary>
                    <ol>
                      {trace.events.map((event, n) => (
                        <li key={n}>
                          {
                            (
                              { pause: "中断", ack: "回执", resume: "续作", cancel: "取消" } as Record<
                                string,
                                string
                              >
                            )[event.kind] || event.kind
                          }
                          　任务 {event.task} / 请求 {event.request} / 实例 {event.instance} {event.point}
                          <strong>　{trace.blocked.find((b) => b.index === n + 1)?.reason || "已接受"}</strong>
                        </li>
                      ))}
                    </ol>
                  </details>
                );
              })}
            </>
          ) : selected && item.targets ? (
            <>
              <div className="bp-method-filters">
                <label>
                  检查对象{" "}
                  <select value={targetIndex} onChange={(e) => setTargetIndex(Number(e.target.value))}>
                    {item.targets.map((t, i) => (
                      <option key={i} value={i}>
                        {t.name}（{t.station}） · {t.step} {t.caption}{" "}
                        {t.instance ? " · 实例 " + t.instance : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <button type="button" onClick={() => onLocate(selected.station, selected.step)}>
                  定位到蓝图
                </button>
              </div>
              <code>
                A　{selected.inputs[0]}　 /　 B　{selected.inputs[1]}
              </code>
              <PredicateComparison target={selected} />
              {item.saved_experiment && (
                <p>已锁定反例 · 首次分歧 {time(item.saved_experiment.divergence_ms)}</p>
              )}
              <PrivateMethod
                key={selected.station + selected.step + String(selected.instance) + JSON.stringify(inputs)}
                project={project}
                target={selected}
                samples={inputs}
                onApproved={() => setRetry((n) => n + 1)}
                history={(report.drafts ?? []).filter((x) => {
                  const b = x.definition.binding;
                  if (!b) return false;
                  return (
                    b.station === selected.station &&
                    b.step === selected.step &&
                    (b.instance ?? null) === (selected.instance ?? null)
                  );
                })}
              />
            </>
          ) : (
            <div className="bp-card" role="status">
              <strong>当前版本暂未匹配到双路反馈检查对象</strong>
              <p>
                本方法会自动识别工站步序中的双路布尔等待条件（例如 <code>S1.Active AND S2.Active</code>、
                <code>S1.Active AND NOT S2.Active</code>、<code>Cyl.AtA AND NOT Cyl.AtB</code> 或{" "}
                <code>NOT Dock.ToolPresent</code>）。当前工程共有 {activeStations.length} 个启用工站，若需核对双路传感器/执行器一致性，可在步骤 ② 为对应等待步添加双路反馈条件。
              </p>
              {activeStations[0] && activeStations[0].steps[0] && (
                <button
                  type="button"
                  onClick={() => onLocate(activeStations[0].station, activeStations[0].steps[0].step)}
                >
                  前往 {activeStations[0].name} 编辑步序 ↗
                </button>
              )}
            </div>
          )}
          <p className="bp-muted">{item.definition.diagnosis}</p>
        </>
      )}
      {item?.targets && (
        <p className="bp-muted">
          只比较输入区间与判据计时，修改时长后移出输入框生效。不修改工艺，不写入 PLC。
        </p>
      )}
    </section>
  );
}
