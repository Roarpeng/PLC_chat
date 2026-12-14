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
export type MethodReview = {
  drafts?: MethodDraft[];
  locked: boolean;
  methods: {
    ref: { sha256: string; version: number; scope: string; id: string };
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
    traces?: {
      label: string;
      events: { kind: string; task: string; request: string; instance: string; point?: string }[];
      accepted: number[];
      blocked: { index: number; reason: string }[];
      pending: boolean;
    }[];
  }[];
};

const stateText = (value: Sensor) => (value === null ? "缺测" : value ? "1" : "0");
const outcome = (value: Sensor) => (value === null ? "未知" : value ? "满足" : "等待");
const time = (value: number | null) => (value === null ? "未发生" : value + " ms");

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
}: {
  project: BlueprintRecord;
  target: Target;
  samples: Sample[];
  history: MethodDraft[];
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
            <p role="status">已入库。请在「需求与交接」预览方法版本变更，经审查应用后才约束新的离线构建。</p>
          )}
        </div>
      )}
    </details>
  );
}

export function BlueprintMethods({
  project,
  onLocate,
}: {
  project: BlueprintRecord;
  onLocate: (station: string, step: number) => void;
}) {
  const [inputs, setInputs] = useState<Sample[]>([{ label: "区间", a: false, b: true, duration_ms: 500 }]);
  const [report, setReport] = useState<MethodReview | null>(null);
  const [error, setError] = useState("");
  const [index, setIndex] = useState(0);
  const [targetIndex, setTargetIndex] = useState(0);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let ignore = false;
    setReport(null);
    setError("");
    blueprintApi<MethodReview>(project.project_id, "/methods/review", "POST", {
      spec_hash: project.spec_hash,
      samples: inputs,
    })
      .then((data) => {
        if (!ignore) setReport(data);
      })
      .catch((err) => {
        if (!ignore) setError(String(err.message || err));
      });
    return () => {
      ignore = true;
    };
  }, [project.project_id, project.spec_hash, inputs, retry]);
  const item = report?.methods[index];
  const selected = item?.targets?.[targetIndex];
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
      {!report && !error && <p>核对方法与工位…</p>}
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
          {item.definition.check==="resource_recovery/1"? <p>资源与恢复方法已锁定。可在「资源与恢复」中选择本版回放，按原声明复核。</p> : item.instances ? (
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
          ) : item.traces ? (
            <>
              <p className="bp-muted">以下为方法库合成事件，仅验证续作规则。展开可核对事件顺序和拦截原因。</p>
              {item.traces.map((trace, i) => (
                <details key={i}>
                  <summary>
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
                          )[event.kind]
                        }
                        　任务 {event.task} / 请求 {event.request} / 实例 {event.instance} {event.point}
                        <strong>　{trace.blocked.find((b) => b.index === n + 1)?.reason || "已接受"}</strong>
                      </li>
                    ))}
                  </ol>
                </details>
              ))}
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
                history={(report.drafts ?? []).filter((x) => {
                  const b = x.definition.binding;
                  if(!b)return false;
                  return (
                    b.station === selected.station &&
                    b.step === selected.step &&
                    (b.instance ?? null) === (selected.instance ?? null)
                  );
                })}
              />
            </>
          ) : (
            <p>当前版本未找到适用的双路判断条件。</p>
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
