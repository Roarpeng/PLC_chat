import { useState } from "react";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";
import "./coordination.css";

type Contact = {
  key: string;
  expected: boolean;
  label: string;
  device?: string;
  location: string;
  inputs: { address: string; key: string }[];
};
export type Policy = {
  source: string;
  timeout_ms: number;
  restart?: "review_idle";
  controls: {
    index: number;
    name: string;
    members: {
      station: string;
      number: number;
      name: string;
      request: number;
      hold: number;
      path?: number[];
      children?: string[];
      contacts: Contact[];
    }[];
  }[];
};
type Result = {
  questions: string[];
  spec_hash: string;
  policy: Record<string, unknown>;
  summary: Policy;
  source?: string;
};
export type ControlState = {
  locked: boolean;
  reviewed: boolean;
  pending_exit?: { zone: number; station: string }[];
  blackout?: {
    last_scan?: number;
    task?: number;
    steps: Record<string, number>;
    claims: {
      name: string;
      owner?: string;
      ticket: number;
      waiting: string[];
    }[];
  };
  refusal?: string;
  checkpoint?: {
    reason: string;
    task: number;
    zone: number;
    station: string;
    step: number;
    epoch: number;
  };
  zones: {
    name: string;
    owner?: string;
    ticket: number;
    requests: string[];
    waiting: string[];
    inside: string[];
    pending_ms: number;
    wait_ms: Record<string, number>;
    release_ok: Record<string, boolean>;
  }[];
};
const reasons: Record<string, string> = {
  restart: "重新上电 · 等待复核",
  task_changed: "任务变更",
  cancel: "取消",
  release_timeout: "释放超时",
  wait_timeout: "排队超时",
  conflict: "占用冲突",
  reentry: "重复进入",
  invalid_task: "任务号无效",
  fault: "设备异常",
};
type Frame = {
  scan: number;
  coordination?: ControlState;
  stations?: Record<
    string,
    { step?: number; observations?: Record<string, unknown> }
  >;
};
export function releaseEvidence(
  frames: Frame[],
  state: ControlState,
  policy: Policy,
) {
  const checkpoint = state.checkpoint;
  if (!checkpoint || checkpoint.reason !== "release_timeout") return;
  const m = policy.controls[checkpoint.zone - 1]?.members.find(
    (x) => x.station === checkpoint.station,
  );
  if (!m) return;
  let tripIndex = frames.findIndex((f) => f.coordination === state);
  if (tripIndex < 0) return;
  while (
    tripIndex > 0 &&
    !frames[tripIndex].coordination?.blackout &&
    frames[tripIndex - 1].coordination?.checkpoint?.epoch === checkpoint.epoch
  )
    tripIndex--;
  const sample = frames[tripIndex - 1];
  const observations = sample?.stations?.[m.station]?.observations;
  let last = -1;
  for (let i = tripIndex - 1; i >= 0; i--) {
    const z = frames[i].coordination?.zones[checkpoint.zone - 1];
    if (z?.ticket !== state.zones[checkpoint.zone - 1]?.ticket) break;
    if (z?.inside.includes(m.station)) {
      last = i - 1;
      break;
    }
  }
  const observed = frames[last]?.stations?.[m.station]?.step;
  const step =
    observed != null && (m.path ?? [m.hold]).includes(observed)
      ? observed
      : m.hold;
  return {
    m,
    step,
    last,
    sample: sample?.scan,
    contacts: m.contacts
      .map((c) => {
        const v = observations?.[c.key];
        const actual =
          v === true || v === 1 ? 1 : v === false || v === 0 ? 0 : undefined;
        return { ...c, actual };
      })
      .filter((c) => c.actual !== Number(c.expected)),
  };
}
export function milestones(frames: Frame[], policy?: Policy) {
  const entries: [string, (s: ControlState) => boolean][] = [
    ["重新上电", (s) => !!s.blackout],
    [
      "嵌套占用",
      (s) =>
        s.zones.some(
          (z, i) =>
            !!z.owner &&
            s.zones
              .slice(0, i)
              .some(
                (prev, j) =>
                  prev.owner === z.owner &&
                  policy?.controls[j]?.members.some(
                    (m) =>
                      m.station === z.owner && m.children?.includes(z.name),
                  ),
              ),
        ),
    ],
    ["首次排队", (s) => s.zones.some((z) => z.waiting.length > 0)],
    ["首次中止", (s) => s.locked && s.checkpoint?.reason !== "restart"],
    ["复位被拒", (s) => !!s.refusal],
    ["复核通过", (s) => s.reviewed],
  ];
  return entries
    .flatMap(([label, match]) => {
      const i = frames.findIndex(
        (f) => f.coordination && match(f.coordination),
      );
      return i < 0 ? [] : [{ label, i, scan: frames[i].scan }];
    })
    .sort((a, b) => a.i - b.i);
}
export function CoordinationCard({
  policy,
  state,
  jump,
  frames,
  seek,
}: {
  policy: Policy;
  state?: ControlState;
  jump?: (sid: string, n: number) => void;
  frames?: Frame[];
  seek?: (index: number) => void;
}) {
  const events = frames ? milestones(frames, policy) : [];
  const cut =
    state?.checkpoint?.reason === "restart"
      ? frames
          ?.slice(0, frames.findIndex((x) => x.coordination === state) + 1)
          .reverse()
          .find((f) => f.coordination?.blackout)?.coordination?.blackout
      : undefined;
  const cause = frames && state && releaseEvidence(frames, state, policy);
  const name = (id: string) =>
    policy.controls.flatMap((z) => z.members).find((m) => m.station === id)
      ?.name || id;
  return (
    <section className="cc">
      <div className="cc-line">
        <strong>资源互锁 · {policy.controls.length} 个区域</strong>
        <span>按列表优先 · 等待与释放时限 {policy.timeout_ms} ms</span>
        <b>
          {state?.locked
            ? "中止锁定"
            : state?.reviewed
              ? "复核已通过"
              : "离线工程"}
        </b>
      </div>
      {policy.restart && (
        <small>
          重新上电后清空任务与许可，全部区域退出反馈复核通过后，显式复位回待命。
        </small>
      )}
      {seek && events.length > 0 && (
        <div className="cc-events">
          {events.map((e) => (
            <button key={e.label} type="button" onClick={() => seek(e.i)}>
              {e.label} #{e.scan}
            </button>
          ))}
        </div>
      )}
      {state?.checkpoint && (
        <div className="cc-lock">
          <strong>
            {reasons[state.checkpoint.reason] || state.checkpoint.reason} ·
            禁止新动作
          </strong>
          {state.checkpoint.reason === "restart" ? (
            <>
              <span>已撤销原许可 · 禁止自动重发</span>
              {cut && (
                <div className="cc-evidence">
                  <strong>
                    断电前记录 {cut.last_scan ? "#" + cut.last_scan : "未知"} ·
                    原任务 {cut.task ?? "未知"}
                  </strong>
                  {cut.claims.map((z) => (
                    <span key={z.name}>
                      {z.name} ·{" "}
                      {z.owner
                        ? name(z.owner) + " 第 " + cut.steps[z.owner] + " 步"
                        : "无持有者"}
                    </span>
                  ))}
                </div>
              )}
              <div className="cc-evidence">
                {state.pending_exit?.length
                  ? state.pending_exit.map((p) => (
                      <span key={p.zone + p.station}>
                        待核对 · {policy.controls[p.zone - 1]?.name} /{" "}
                        {name(p.station)}
                      </span>
                    ))
                  : "退出反馈已满足，仍需核对故障、握手、任务清零与复位条件"}
              </div>
            </>
          ) : (
            <span>
              任务 {state.checkpoint.task} · 第 {state.checkpoint.epoch} 轮 ·{" "}
              {name(state.checkpoint.station)} · 中止前第{" "}
              {state.checkpoint.step} 步
            </span>
          )}
          {cause && (
            <div className="cc-evidence">
              <strong>
                追溯占用步 {cause.step} · 锁定依据
                {cause.sample ? " #" + cause.sample : "缺测"}
              </strong>
              {cause.contacts.map((c) => (
                <span key={c.key}>
                  {c.label} {c.device}{" "}
                  {c.inputs.map((p) => p.address).join(" / ")} · 期望{" "}
                  {Number(c.expected)}，
                  {c.actual === undefined ? "缺少反馈" : "回放值 " + c.actual}
                </span>
              ))}
              {seek && cause.last >= 0 && (
                <button
                  type="button"
                  onClick={() => {
                    jump?.(cause.m.station, cause.step);
                    seek(cause.last);
                  }}
                >
                  返回最后占用 #{frames?.[cause.last].scan}
                </button>
              )}
            </div>
          )}
          {state.refusal && <p>拒绝复位 · {state.refusal}</p>}
        </div>
      )}
      {policy.controls.map((zone, i) => {
        const z = state?.zones[i];
        return (
          <details key={i} open={!jump}>
            <summary>
              {zone.name}　
              {z
                ? z.owner
                  ? (state?.locked ? "等待释放 · " : "持有许可 · ") +
                    name(z.owner) +
                    " / 请求轮次 " +
                    z.ticket
                  : "空闲"
                : "共 " + zone.members.length + " 台设备"}
              {z?.waiting.length
                ? "　等待 · " + z.waiting.map(name).join("、")
                : ""}
              {z?.pending_ms ? "　尚未释放 " + z.pending_ms + " ms" : ""}
            </summary>
            {zone.members.map((m, j) => (
              <div className="cc-member" key={m.station}>
                <strong>
                  {j + 1} · {m.name}
                </strong>
                <span>
                  <button
                    type="button"
                    disabled={!jump}
                    onClick={() => jump?.(m.station, m.request)}
                  >
                    申请 {m.request}
                  </button>{" "}
                  →{" "}
                  {(m.path ?? [m.hold]).map((n) => (
                    <button
                      type="button"
                      key={n}
                      disabled={!jump}
                      onClick={() => jump?.(m.station, n)}
                    >
                      占用 {n}
                    </button>
                  ))}
                  {!!m.children?.length && (
                    <small>包含 {m.children.join("、")}</small>
                  )}
                </span>
                <span>
                  退出后全部满足　
                  {m.contacts
                    .map(
                      (c) =>
                        c.label +
                        " (" +
                        c.key +
                        ") = " +
                        Number(c.expected) +
                        (c.inputs.length
                          ? " · " +
                            c.inputs
                              .map((p) => p.address || "待接线")
                              .join(" / ")
                          : ""),
                    )
                    .join("、")}
                  {z?.waiting.includes(m.station) && (
                    <strong> · 等待许可 {z.wait_ms[m.station]} ms</strong>
                  )}
                </span>
              </div>
            ))}
          </details>
        );
      })}
      <small>
        自动步序执行互锁，手动动作仅做离线推演。取消、超时或冲突中止全单元。资源释放并核对原任务与断点后人工复位，回到待命，不自动续作。不替代现场安全功能。
      </small>
    </section>
  );
}
export function CoordinationIntake({
  project,
  submit,
}: {
  project: BlueprintRecord;
  submit?: (p: Record<string, unknown>, s: string) => void;
}) {
  const [text, edit] = useState(""),
    [data, set] = useState<Result>(),
    [busy, working] = useState(false),
    [error, fail] = useState("");
  const llmOffline = Boolean(project.llm_status && !project.llm_status.configured);
  async function analyze() {
    working(true);
    fail("");
    set(undefined);
    try {
      set(
        await blueprintApi<Result>(
          project.project_id,
          "/coordination/understand",
          "POST",
          { spec_hash: project.spec_hash, prompt: text, require_llm: false },
        ),
      );
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally {
      working(false);
    }
  }
  return (
    <details className="cc-intake">
      <summary>为已有蓝图补充资源与恢复规则</summary>
      {project.project?.coordination && (
        <>
          <p>
            当前版本包含 {project.project.coordination.controls.length}{" "}
            个互斥区。草案会整体替换规则，请写全需要保留的区域。
          </p>
          <CoordinationCard policy={project.project.coordination} />
        </>
      )}
      {llmOffline && (
        <p className="bp-badge" role="status">
          离线规则模式：未连接大模型时将使用确定性规则解析明确写出的区域、工站与步号；也可在步骤 ④「资源与恢复」直接点选送审。
        </p>
      )}
      <p>
        写明区域名、参与设备的先后顺序、申请步、连续占用步骤、释放反馈及超时。嵌套区按从外到内列出。可声明重新上电后锁定并经人工复核回待命。
      </p>
      <textarea
        aria-label="资源与恢复工艺要求"
        rows={5}
        value={text}
        maxLength={4000}
        disabled={busy}
        onChange={(e) => {
          edit(e.target.value);
          set(undefined);
          fail("");
        }}
      />
      <button
        type="button"
        disabled={busy || !text.trim()}
        onClick={() => void analyze()}
      >
        {busy ? "正在解析…" : llmOffline ? "离线解析互锁规则" : "AI 解析互锁要求"}
      </button>
      {error && <p role="alert">{error}</p>}
      {data?.source === "deterministic" && (
        <small>已按离线确定性规则解析，请核对下方互斥区与步号。</small>
      )}
      {data?.questions?.map((q, i) => (
        <p key={i}>
          待确认 ·{" "}
          {q
            .replaceAll("coordination", "互锁规则")
            .replaceAll("review_reset", "人工复核后复位")}
        </p>
      ))}
      {data?.summary && (
        <>
          <CoordinationCard policy={data.summary} />
          <button
            type="button"
            disabled={!submit || data.spec_hash !== project.spec_hash}
            onClick={() => submit?.(data.policy, text)}
          >
            按上述规则生成蓝图草案
          </button>
        </>
      )}
    </details>
  );
}
