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
  controls: {
    index: number;
    name: string;
    members: {
      station: string;
      number: number;
      name: string;
      request: number;
      hold: number;
      contacts: Contact[];
    }[];
  }[];
};
type Result = {
  questions: string[];
  spec_hash: string;
  policy: Record<string, unknown>;
  summary: Policy;
};
export type ControlState = {
  locked: boolean;
  reviewed: boolean;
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
  stations?: Record<string, { observations?: Record<string, unknown> }>;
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
  const tripIndex = frames.findIndex(
    (f) => f.coordination?.checkpoint?.epoch === checkpoint.epoch,
  );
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
  return {
    m,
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
export function milestones(frames: Frame[]) {
  const entries: [string, (s: ControlState) => boolean][] = [
    ["首次排队", (s) => s.zones.some((z) => z.waiting.length > 0)],
    ["首次中止", (s) => s.locked],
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
  const events = frames ? milestones(frames) : [];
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
          <span>
            任务 {state.checkpoint.task} · 第 {state.checkpoint.epoch} 轮 ·{" "}
            {name(state.checkpoint.station)} · 中止前第 {state.checkpoint.step}{" "}
            步
          </span>
          {cause && (
            <div className="cc-evidence">
              <strong>
                追溯占用步 {cause.m.hold} · 锁定依据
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
                    jump?.(cause.m.station, cause.m.hold);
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
                  <button
                    type="button"
                    disabled={!jump}
                    onClick={() => jump?.(m.station, m.hold)}
                  >
                    占用 {m.hold}
                  </button>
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
        仅用于标准自动步序。取消、超时或冲突中止全单元。资源释放并核对原任务与断点后人工复位，回到待命，不自动续作。不替代现场安全功能。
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
          { spec_hash: project.spec_hash, prompt: text },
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
      {project.project?.coordination&&<>
        <p>当前版本包含 {project.project.coordination.controls.length} 个互斥区。草案会整体替换规则，请写全需要保留的区域。</p>
        <CoordinationCard policy={project.project.coordination}/>
      </>}
      <p>
        写明区域名、参与设备的先后顺序、申请和占用步号、释放反馈及超时。当前支持异常全单元中止、人工复核复位。AI
        只读取这段文字、设备名、步骤与反馈目录。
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
        {busy ? "正在解析…" : "AI 解析互锁要求"}
      </button>
      {error && <p role="alert">{error}</p>}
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
