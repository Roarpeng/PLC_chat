import { useState, useEffect } from "react";
import { blueprintApi, type BlueprintRecord, type CellReplay } from "../state/stationWorkspace";
import type { ReplayComparePayload } from "./BlueprintReplayPanel";
import {ModeReview,type ActionOption} from "./ModeReview";
import "./resource-review.css";

type Contact = {
  label: string;
  driver: string;
  device: string;
  location: string;
  provider?: string;
  inputs: { key: string; pin: string; address: string; source: string; row?: number }[];
};
type Catalog = Record<
  string,
  {
    label: string;
    steps: { number: number; label: string; wait?: string; actions?: string[] }[];
    contacts: Record<string, Contact>;
    clients: string[];
  }
>;
type Claim = { station: string; request: number[]; hold: number[]; release: Record<string, boolean> };
type Resource = { name: string; members: Claim[] };
type Scenario = { resources: Resource[]; delay_resource: string; delay_station: string; delay_until: number };
type Checkpoint = {
  station: string;
  pause: number;
  inspect: number;
  point: number;
  owner: string;
  event: string;
};
type Config = { scenario: Scenario; checkpoint: Checkpoint | null; replay_id: string };
type Owner = {
  station: string;
  entry: number;
  step: number;
  from: number;
  since_ms: number;
  inside: boolean;
  delayed: boolean;
  inputs: { key: string; observed: boolean | null; expected: boolean }[];
};
type State = {
  kind: string;
  owners: Owner[];
  requests: string[];
  released: string[];
  missing: string[];
  blocked: string[];
};
type EventRow = State & { scan: number; resource: string; time_ms: number; cycle: string[] };
type History = { scan: number; time_ms: number; resources: Record<string, State>; cycle: string[] };
type Report = {
  fingerprint: string;
  digest: string;
  hypothetical: boolean;
  events: EventRow[];
  history: History[];
  recovery?: {
    task: number | null;
    request: string | null;
    point: number;
    station: string;
    owner: string;
    ack_scan: number | null;
    reset_scan: number | null;
    eligible: boolean;
    reasons: string[];
    events?: { task: string; request: string; instance: string; kind: string; point?: string }[];
    event_check?: { blocked: { index: number; reason: string }[] };
  };
};
type Draft = {
  digest: string;
  draft_id: string;
  definition: { title: string; diagnosis: string; author: string; cases: Config[] };
};
type Options = {
  commands?:ActionOption[];
  devices: Catalog;
  replays: { replay_id: string; length: number; name: string; sampled: boolean }[];
  saved: (Config & { id: string; created_at: string })[];
  locked: { title: string; case: Config }[];
  drafts: Draft[];
};
export type AnalysisAnchor = Config & { pid: string; hash: string; scan: number; report: Report };
type Props = {
  anchor?: AnalysisAnchor;
  onCoordinate?:(policy:Record<string,unknown>,source:string)=>void;
  initialStation?: string;
  onAnchor?: (anchor: AnalysisAnchor) => void;
  project: BlueprintRecord;
  locate: (sid: string, n: number) => void;
  setReplay: (r: ReplayComparePayload | null) => void;
  setIndex: (i: number) => void;
};
const blank = (): Claim => ({ station: "", request: [], hold: [], release: {} });
const zone = (): Resource => ({ name: "", members: [blank(), blank()] });
const empty = (): Scenario => ({
  resources: [zone()],
  delay_resource: "",
  delay_station: "",
  delay_until: 0,
});
const kinds: Record<string, string> = {
  held: "占用中",
  request: "申请中",
  free: "空闲",
  waiting: "等待释放",
  conflict: "占用冲突",
  unknown: "证据不足",
  competing: "同时申请",
};
const outcomes: Record<string, string> = {
  normal: "原记录",
  cancel: "取消请求",
  late: "取消后迟到回执",
  repeat: "重复续作",
  wrong_task: "旧任务回执",
  wrong_request: "旧请求回执",
  wrong_instance: "其他实例回执",
  wrong_point: "断点不匹配",
};
const bit = (v: boolean | null) => (v == null ? "未知" : v ? "1" : "0");
export function ResourceMemberEditor({
  catalog,
  item,
  index,
  update,
  remove,
}: {
  catalog: Catalog;
  item: Claim;
  index: number;
  update: (m: Claim) => void;
  remove?: () => void;
}) {
  const dev = catalog[item.station];
  const prefix = "参与方 " + (index + 1);
  const contacts = Object.entries(dev?.contacts || {});
  const steps = (key: "request" | "hold", label: string) => {
    if (key === "request") {
      const current = item.request[0];
      return (
        <div className="rr-steps">
          <label>
            {label}（单步）
            <select
              aria-label={prefix + label}
              value={current != null ? String(current) : ""}
              onChange={(e) => {
                const val = e.target.value;
                update({ ...item, request: val ? [+val] : [] });
              }}
            >
              <option value="">＋ 选择唯一申请步</option>
              {dev.steps.map((s) => (
                <option
                  key={s.number}
                  disabled={item.hold.includes(s.number)}
                  value={s.number}
                >
                  {s.number} · {s.label}
                </option>
              ))}
            </select>
          </label>
          {current != null && (
            <button
              type="button"
              onClick={() => update({ ...item, request: [] })}
            >
              {current} · {dev.steps.find((s) => s.number === current)?.label || "步骤已变化"} ×
            </button>
          )}
        </div>
      );
    }
    return (
      <div className="rr-steps">
        <label>
          {label}
          <select
            aria-label={prefix + label}
            value=""
            onChange={(e) => {
              if (e.target.value) update({ ...item, hold: [...item.hold, +e.target.value] });
            }}
          >
            <option value="">＋ 选择步骤</option>
            {dev.steps.map((s) => (
              <option
                key={s.number}
                disabled={item.request.includes(s.number) || item.hold.includes(s.number)}
                value={s.number}
              >
                {s.number} · {s.label}
              </option>
            ))}
          </select>
        </label>
        {item.hold.map((n) => (
          <button
            type="button"
            key={n}
            onClick={() => update({ ...item, hold: item.hold.filter((v) => v !== n) })}
          >
            {n} · {dev.steps.find((s) => s.number === n)?.label || "步骤已变化"} ×
          </button>
        ))}
      </div>
    );
  };
  return (
    <div className="rr-member">
      <div className="rr-between">
        <label>
          {prefix}
          <select
            aria-label={prefix + "设备"}
            value={item.station}
            onChange={(e) => update({ ...blank(), station: e.target.value })}
          >
            <option value="">选择工站实例</option>
            {Object.entries(catalog).map(([id, s]) => (
              <option value={id} key={id}>
                {s.label} · {id}
              </option>
            ))}
          </select>
        </label>
        {remove && (
          <button type="button" onClick={remove}>
            移除参与方
          </button>
        )}
      </div>
      {dev && (
        <>
          <small>
            调用方 / 分配关系 (clients)：
            {dev.clients && dev.clients.length > 0
              ? dev.clients.map((cid) => catalog[cid]?.label || cid).join("、")
              : "无（独立或直连工站）"}
          </small>
          <div className="rr-cols">
            {steps("request", "申请步骤")}
            {steps("hold", "占用步骤")}
          </div>
          {item.hold.map((n) => {
            const s = dev.steps.find((x) => x.number === n);
            return (
              s && (
                <small key={n}>
                  第 {n} 步 · {s.actions?.join("、") || "无进入调用"} · {s.wait || "按步序转换"}
                </small>
              )
            );
          })}
          <label>
            退出占用步后的释放条件（全部满足）
            <select
              aria-label={prefix + "释放反馈"}
              value=""
              onChange={(e) => {
                if (e.target.value) update({ ...item, release: { ...item.release, [e.target.value]: true } });
              }}
            >
              <option value="">＋ 选择布尔反馈</option>
              {contacts.map(([k, p]) => (
                <option key={k} disabled={k in item.release} value={k}>
                  {p.label} · {k}
                </option>
              ))}
            </select>
          </label>
          {Object.entries(item.release).map(([k, v]) => (
            <div className="rr-contact" key={k}>
              <code>{k}</code>
              <select
                aria-label={prefix + k + "期望值"}
                value={v ? "1" : "0"}
                onChange={(e) =>
                  update({ ...item, release: { ...item.release, [k]: e.target.value === "1" } })
                }
              >
                <option value="1">1 · 接通</option>
                <option value="0">0 · 断开</option>
              </select>
              <button
                type="button"
                aria-label={"删除条件 " + k}
                onClick={() =>
                  update({
                    ...item,
                    release: Object.fromEntries(Object.entries(item.release).filter(([x]) => x !== k)),
                  })
                }
              >
                ×
              </button>
            </div>
          ))}
        </>
      )}
    </div>
  );
}

export function ResourceDirectCoordination({
  scenario,
  coordinationReady,
  configured,
  hasRecord,
  report,
  snapshot,
  scan,
  onCoordinate,
}: {
  scenario: Scenario;
  coordinationReady: boolean;
  configured?: BlueprintRecord["project"]["coordination"];
  hasRecord: boolean;
  report?: Report;
  snapshot?: History;
  scan: number;
  onCoordinate: (policy: Record<string, unknown>, source: string) => void;
}) {
  return (
    <details className="rr-zone" open={!hasRecord}>
      <summary>将资源声明用于蓝图与 AF 工程（可直接编排并送审，无需先跑回放）</summary>
      <p>
        按参与方列表排序。申请步需为单个无动作步骤并直接转到占用步，退出且全部反馈符合才释放。异常中止全单元，经人工复核回待命，不自动续作。
      </p>
      {report && snapshot && (
        <p className={report.events.some((e) => e.kind === "conflict") ? "rr-warning" : "rr-good"}>
          已结合回放 #{scan} 复核：
          {report.events.some((e) => e.kind === "conflict")
            ? "检测到逻辑占用冲突，请核对后再送审"
            : "未发现逻辑占用冲突"}
        </p>
      )}
      <form
        className="rr-tools"
        onSubmit={(e) => {
          e.preventDefault();
          if (!coordinationReady) return;
          const values = new FormData(e.currentTarget);
          const restart = values.has("restart");
          onCoordinate(
            {
              resources: scenario.resources,
              timeout_ms: Number(values.get("timeout")),
              priority: "listed",
              recovery: "review_reset",
              ...(restart ? { restart: "review_idle" } : {}),
            },
            String(values.get("basis")) +
              (restart ? "。掉电后全部退出反馈复核，显式复位至待命。" : ""),
          );
        }}
      >
        <label>
          <input type="checkbox" name="restart" defaultChecked={!!configured?.restart} /> 掉电后锁定，核对全部退出反馈并复位回待命
        </label>
        <label>
          等待与释放超时（ms）
          <input
            required
            name="timeout"
            type="number"
            min={1}
            max={86400000}
            defaultValue={configured?.timeout_ms ?? 5000}
          />
        </label>
        <label>
          编排依据
          <input
            name="basis"
            required
            maxLength={500}
            defaultValue={configured?.source || "共享互斥区域防干涉编排"}
          />
        </label>
        <button type="submit" className="bp-primary" disabled={!coordinationReady}>
          送审资源互锁草案
        </button>
      </form>
      {!coordinationReady && (
        <small className="rr-warning">
          请先填写共享资源名称，并为至少两个参与方选择唯一申请步、占用步与释放反馈。
        </small>
      )}
    </details>
  );
}

export function ResourceReview({
  project,
  locate,
  setReplay,
  setIndex,
  anchor,
  onAnchor,onCoordinate,
  initialStation,
}: Props) {
  const { project_id: pid, spec_hash: hash } = project;
  const [options, setOptions] = useState<Options>();
  const back = !initialStation && anchor?.pid === pid && anchor.hash === hash ? anchor : null;
  const configured=project.project?.coordination;
  const currentScenario=():Scenario=>({
    ...empty(),resources:(configured?.controls??[]).map(z=>({
      name:z.name,members:z.members.map(m=>({
        station:m.station,request:[m.request],hold:m.path??[m.hold],
        release:Object.fromEntries(m.contacts.map(c=>[c.key,c.expected])),
      }))
    }))
  })
  const [scenario, setScenario] = useState(() => {
    if(!back&&!initialStation&&configured)return currentScenario();
    const s = empty();
    if (initialStation) s.resources[0].members[0].station = initialStation;
    return back?.scenario ?? s;
  });
  const [id, setId] = useState(back?.replay_id ?? "");
  const [cp, setCP] = useState<Checkpoint | null>(back?.checkpoint ?? null);
  const [report, setReport] = useState<Report | undefined>(back?.report);
  const [scan, setScan] = useState(back?.scan ?? 1);
  const [msg, tell] = useState(""),
    [error, fail] = useState("");
  const [working, busy] = useState(false),
    [refresh, rerun] = useState(0);
  const [selectedDraft, inspect] = useState<Draft>();
  useEffect(() => {
    let alive = true;
    blueprintApi<Options>(pid, "/resources?spec_hash=" + hash)
      .then((o) => {
        if (alive) setOptions(o);
      })
      .catch((e) => {
        if (alive) fail(e.message);
      });
    return () => {
      alive = false;
    };
  }, [pid, hash, refresh]);
  useEffect(() => {
    if (report && options) document.getElementById("resource-results")?.scrollIntoView({ block: "nearest" });
  }, [report, !!options]);
  const data = options?.devices || {};
  const record = options?.replays.find((x) => x.replay_id === id);
  const length = record?.length || 1;
  const stationName = (s: string) => data[s]?.label || s;
  const ids = [
    ...new Set(scenario.resources.flatMap((z) => z.members.map((m) => m.station)).filter(Boolean)),
  ];
  const snapshot = report?.history[scan - 1];
  const reset = () => {
    setReport(undefined);
    tell("");
    fail("");
    inspect(undefined);
  };
  function update(s: Scenario) {
    reset();
    if (
      !s.resources.some(
        (r) => r.name === s.delay_resource && r.members.some((m) => m.station === s.delay_station),
      )
    )
      s = { ...s, delay_resource: "", delay_station: "", delay_until: 0 };
    if (cp && !s.resources.some((r) => r.members.some((m) => m.station === cp.station))) setCP(null);
    setScenario(s);
  }
  function changeCP(c: Checkpoint | null) {
    reset();
    setCP(c);
  }
  function updateZone(i: number, z: Resource) {
    update({ ...scenario, resources: scenario.resources.map((a, k) => (k === i ? z : a)) });
  }
  function restore(cfg: Config, template = false) {
    reset();
    setScenario(cfg.scenario);
    setCP(template ? null : cfg.checkpoint);
    setId(template ? "" : cfg.replay_id);
    setScan(1);
    if (template) tell("已载入方法声明。请改用本版记录核对，恢复断点需重新选择。");
  }
  async function act(fn: () => Promise<void>) {
    busy(true);
    fail("");
    tell("");
    try {
      await fn();
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally {
      busy(false);
    }
  }
  const body = { spec_hash: hash, replay_id: id, scenario, checkpoint: cp };
  async function run() {
    setReport(undefined);
    const r = await blueprintApi<Report>(pid, "/resources/analyze", "POST", body);
    setReport(r);
    const featured =
      r.events.find((e) => e.kind === "conflict" || e.cycle.length) ||
      r.events.find((e) => e.kind === "waiting" || e.kind === "unknown") ||
      r.events.find((e) => e.kind === "held");
    setScan(cp?.inspect || featured?.scan || 1);
  }
  async function jump(station: string, n: number, at: number) {
    const data = await blueprintApi<CellReplay>(pid, "/analysis/replays/" + id + "?spec_hash=" + hash);
    if (data.project_id !== pid || data.spec_hash !== hash || !data.trace[at - 1])
      throw Error("当前版本没有对应扫描");
    setReplay({ before: data, after: data, scenario_name: record?.name, first_diff_scan: -1 });
    setIndex(at - 1);
    if (report) onAnchor?.({ pid, hash, scan, report, replay_id: id, scenario, checkpoint: cp });
    locate(station, n);
  }
  async function storeReport() {
    await blueprintApi(pid, "/resources/save", "POST", { ...body, expected_digest: report?.digest });
    tell("已保存本版的分析记录，可从需求与交接导出。");
    rerun((x) => x + 1);
  }
  const coordinationReady =
    scenario.resources.length > 0 &&
    scenario.resources.every(
      (z) =>
        z.name.trim() &&
        z.members.length >= 2 &&
        z.members.every(
          (m) => m.station && m.request.length === 1 && m.hold.length > 0 && Object.keys(m.release).length > 0,
        ),
    );
  const enabled = !!record && coordinationReady;
  const review = report?.recovery;
  const feedback = (owner: Owner) => (
    <div className="rr-owner" key={owner.station}>
      <div className="rr-between">
        <strong>
          {stationName(owner.station)} ·{" "}
          {owner.inside ? "仍在占用步" : owner.delayed ? "假设延迟释放" : "已退出，等待反馈"}
        </strong>
        <span>
          起始 #{owner.from} · {snapshot!.time_ms - owner.since_ms} ms
        </span>
      </div>
      <button onClick={() => void act(() => jump(owner.station, owner.entry, owner.from))}>
        追到占用起点 · 第 {owner.entry} 步 ↗
      </button>
      <button onClick={() => void act(() => jump(owner.station, owner.step, scan))}>
        查看当前第 {owner.step} 步 ↗
      </button>
      {owner.inputs.map((input) => {
        const info = data[owner.station].contacts[input.key];
        return (
          <div key={input.key} className="rr-reading">
            <strong>
              {info.label} · {input.key}
            </strong>
            {" · "}
            <span className={input.expected === input.observed ? "rr-good" : "rr-warning"}>
              预期 {bit(input.expected)}　观测 {bit(input.observed)}
            </span>
            <small>
              {info.device || info.provider}　{info.location}
            </small>
            {info.inputs.map((pin) => (
              <small key={pin.pin}>
                {pin.pin} · {pin.address || "待绑"}　{pin.source} {pin.row ? "#" + pin.row : ""}
              </small>
            ))}
          </div>
        );
      })}
    </div>
  );
  return (
    <section className="rr" aria-label="资源与恢复分析">
      <div className="rr-between">
        <h2>共享资源与异常恢复</h2>
        <span className="rr-badge">离线分析 · {hash.slice(0, 12)}</span>
      </div>
      <p>按扫描记录复核占用和释放。修改分析条件只影响本次推演。要写入控制程序，须另行生成草案并审查。逻辑冲突不能证明机械碰撞。</p>
      {configured&&<div className="rr-between">
        <span>工程已配置 {configured.controls.length} 个互斥区 · 许可与复位事件见第 ② 步回放</span>
        <button type="button" disabled={working} onClick={()=>{update(currentScenario());setCP(null)}}>载入本版工程规则</button>
      </div>}
      {options && (
        <fieldset disabled={working}>
          {!!options.saved.length && (
            <details>
              <summary>已保存的分析 · {options.saved.length} 份</summary>
              {options.saved.map((r) => (
                <button
                  key={r.id}
                  onClick={() =>
                    void act(async () => {
                      restore(r);
                      const next = await blueprintApi<Report>(pid, "/resources/analyze", "POST", {
                        spec_hash: hash,
                        scenario: r.scenario,
                        replay_id: r.replay_id,
                        checkpoint: r.checkpoint,
                        expected_digest: r.id,
                      });
                      setReport(next);
                      setScan(
                        next.events.find((e) => e.kind === "conflict")?.scan ??
                          r.checkpoint?.inspect ??
                          next.events.find((e) => e.kind === "held")?.scan ??
                          1,
                      );
                    })
                  }
                >
                  {r.scenario.resources.map((z) => z.name).join(" / ")} ·{" "}
                  {r.scenario.delay_until ? "延迟演练" : "原始记录"} ·{" "}
                  {r.checkpoint ? outcomes[r.checkpoint.event] : "仅占用"} · {r.id.slice(0, 8)}
                </button>
              ))}
            </details>
          )}
          {options.locked.map((m) => (
            <button key={m.title} onClick={() => restore(m.case, true)}>
              复用已锁定方法 · {m.title}
            </button>
          ))}
          <label>
            同版本回放
            <select
              value={id}
              aria-label="资源分析回放"
              onChange={(e) => {
                reset();
                setId(e.target.value);
                setCP(null);
              }}
            >
              <option value="">请选择有逐点观测的整机记录</option>
              {options.replays.map((r) => (
                <option key={r.replay_id} value={r.replay_id} disabled={!r.sampled}>
                  {r.name || "未命名记录"} · {r.length} 次扫描 · {r.replay_id.slice(0, 6)}
                  {r.sampled ? "" : " · 缺逐点采样"}
                </option>
              ))}
            </select>
          </label>
          {configured&&record&&<ModeReview key={pid+hash+id} pid={pid} hash={hash} record={record} options={options.commands??[]} restart={!!configured.restart} name={stationName} jump={jump} created={r=>{
            rerun(x=>x+1);reset();setId(r.replay_id);setCP(null);
            setReplay({before:r,after:r,scenario_name:"掉电演练",first_diff_scan:-1});setIndex(0)
            const station=Object.keys(r.trace[0].coordination?.blackout?.steps??{}).find(s=>configured.controls.some(z=>z.members.some(m=>m.station===s)))??configured.controls[0].members[0].station
            locate(station,r.trace[0].stations[station].step)
          }}/>}
          {!options.replays.some((r) => r.sampled) && (
            <p>请在第 ② 步进入设备导入扫描 JSON，或从「循环扫描仿真回放」运行本版场景。</p>
          )}
          {Object.keys(data).length < 2 ? (
            <p>需要至少两台具有可观测布尔反馈的设备。</p>
          ) : (
            <>
              <div className="rr-zone" aria-label="工站调用与分配概览">
                <strong>工站可用布尔反馈与调用方 (clients)</strong>
                <div style={{ display: "flex", flexWrap: "wrap", gap: "8px" }}>
                  {Object.entries(data).map(([sid, info]) => (
                    <span key={sid} className="bp-badge">
                      {info.label}（{sid}） · 调用方：
                      {info.clients?.length ? info.clients.join("、") : "无"}
                    </span>
                  ))}
                </div>
              </div>
              {scenario.resources.map((z, i) => (
                <section className="rr-zone" key={i}>
                  <div className="rr-between">
                    <label>
                      共享资源 {i + 1}
                      <input
                        aria-label={"共享资源 " + (i + 1)}
                        maxLength={64}
                        value={z.name}
                        placeholder="填写区域或机构名称"
                        onChange={(e) => updateZone(i, { ...z, name: e.target.value })}
                      />
                    </label>
                    <button
                      onClick={() => updateZone(i, { ...z, members: [...z.members, blank()] })}
                      disabled={z.members.length >= 24}
                    >
                      ＋ 参与方
                    </button>
                    {scenario.resources.length > 1 && (
                      <button
                        onClick={() =>
                          update({ ...scenario, resources: scenario.resources.filter((_, j) => i !== j) })
                        }
                      >
                        删除资源
                      </button>
                    )}
                  </div>
                  <div className="rr-members">
                    {z.members.map((m, j) => (
                      <ResourceMemberEditor
                        key={j}
                        catalog={data}
                        item={m}
                        index={j}
                        update={(item) =>
                          updateZone(i, { ...z, members: z.members.map((v, k) => (k === j ? item : v)) })
                        }
                        remove={
                          z.members.length > 2
                            ? () => updateZone(i, { ...z, members: z.members.filter((_, k) => k !== j) })
                            : undefined
                        }
                      />
                    ))}
                  </div>
                </section>
              ))}
              <button
                disabled={scenario.resources.length >= 8}
                onClick={() => update({ ...scenario, resources: [...scenario.resources, zone()] })}
              >
                ＋ 新增资源
              </button>
              <small>
                进入占用步骤后保留逻辑占用，只有退出且所有释放反馈符合预期才释放。多资源会一起检查相互等待。
              </small>
              <div className="rr-tools">
                <label>
                  释放对照
                  <select
                    aria-label="释放对照"
                    value={JSON.stringify([scenario.delay_resource, scenario.delay_station])}
                    onChange={(e) => {
                      const [zone, sid] = JSON.parse(e.target.value);
                      update({
                        ...scenario,
                        delay_resource: zone,
                        delay_station: sid,
                        delay_until: sid ? length : 0,
                      });
                    }}
                  >
                    <option value={JSON.stringify(["", ""])}>按原始回放</option>
                    {scenario.resources.flatMap((r, i) =>
                      r.members.map((m, j) =>
                        r.name && m.station ? (
                          <option key={i + ":" + j} value={JSON.stringify([r.name, m.station])}>
                            延迟 · {r.name} / {stationName(m.station)}
                          </option>
                        ) : null,
                      ),
                    )}
                  </select>
                </label>
                {scenario.delay_station && (
                  <label>
                    推迟至第几次扫描结束
                    <input
                      type="number"
                      min={1}
                      max={length}
                      value={scenario.delay_until || ""}
                      onChange={(e) => update({ ...scenario, delay_until: +e.target.value })}
                    />
                  </label>
                )}
                <button
                  onClick={() =>
                    changeCP(
                      cp
                        ? null
                        : { station: "", pause: 1, inspect: length, point: 0, event: "normal", owner: "" },
                    )
                  }
                >
                  {cp ? "移除恢复核对" : "＋ 核对异常恢复"}
                </button>
              </div>
              {cp && (
                <section className="rr-zone">
                  <h3>断点与回执</h3>
                  <p>
                    选择中断帧和复核帧。任务号、当前步骤、请求轮次、回执和复位从原记录读取。这里只检查证据，不会发出续作命令。
                  </p>
                  <div className="rr-tools">
                    <label>
                      中断实例
                      <select
                        value={cp.station}
                        onChange={(e) => changeCP({ ...cp, station: e.target.value, point: 0 })}
                      >
                        <option value="">请选择</option>
                        {ids.map((k) => (
                          <option key={k} value={k}>
                            {stationName(k)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      中断扫描
                      <input
                        type="number"
                        min={1}
                        max={length}
                        value={cp.pause || ""}
                        onChange={(e) => changeCP({ ...cp, pause: +e.target.value })}
                      />
                    </label>
                    <label>
                      复核扫描
                      <input
                        type="number"
                        min={1}
                        max={length}
                        value={cp.inspect || ""}
                        onChange={(e) => changeCP({ ...cp, inspect: +e.target.value })}
                      />
                    </label>
                    <label>
                      断点来源
                      <select value={cp.owner} onChange={(e) => changeCP({ ...cp, owner: e.target.value })}>
                        <option value="">请选择</option>
                        <option value="host">上位机指定</option>
                        <option value="controller">控制器记录</option>
                      </select>
                    </label>
                    <label>
                      核对步号
                      <select value={cp.point} onChange={(e) => changeCP({ ...cp, point: +e.target.value })}>
                        <option value="">请选择</option>
                        {data[cp.station]?.steps.map((s) => (
                          <option value={s.number} key={s.number}>
                            {s.number} · {s.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      核对情形
                      <select value={cp.event} onChange={(e) => changeCP({ ...cp, event: e.target.value })}>
                        {Object.entries(outcomes).map(([key, label]) => (
                          <option key={key} value={key}>
                            {label}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                </section>
              )}
              <div className="rr-tools">
                <button
                  className="bp-primary"
                  disabled={!enabled || (!!cp && (!cp.station || !cp.owner || !cp.pause || !cp.inspect))}
                  onClick={() => void act(run)}
                >
                  分析占用与恢复
                </button>
                {report && <button onClick={() => void act(storeReport)}>保存本次分析</button>}
                {report && (
                  <button
                    onClick={() => {
                      const url = URL.createObjectURL(
                        new Blob([JSON.stringify({ project_id: pid, ...body, report }, null, 2)], {
                          type: "application/json",
                        }),
                      );
                      const a = document.createElement("a");
                      a.href = url;
                      a.download = "resources-" + report.digest.slice(0, 10) + ".json";
                      a.click();
                      setTimeout(() => URL.revokeObjectURL(url), 1000);
                    }}
                  >
                    导出分析记录
                  </button>
                )}
              </div>
              {onCoordinate && !report?.hypothetical && (
                <ResourceDirectCoordination
                  scenario={scenario}
                  coordinationReady={coordinationReady}
                  configured={configured}
                  hasRecord={!!record}
                  report={report}
                  snapshot={snapshot}
                  scan={scan}
                  onCoordinate={onCoordinate}
                />
              )}
            </>
          )}
          {report && snapshot && (
            <>
              <div id="resource-results" className="rr-result">
                <strong>
                  {report.hypothetical ? "延迟释放假设" : "原始扫描"} · #{scan}
                </strong>
                <input
                  aria-label="资源时间线"
                  type="range"
                  min={1}
                  max={report.history.length}
                  value={scan}
                  onChange={(e) => setScan(+e.target.value)}
                />
                <span>{snapshot.time_ms} ms</span>
              </div>
              <div className="rr-bars">
                {scenario.resources.map((zone) => {
                  const segments = report.events.filter((e) => e.resource === zone.name);
                  return (
                    <div key={zone.name}>
                      <span>{zone.name}</span>
                      <div className="rr-lane">
                        {segments.map((entry, i) => {
                          const count = (segments[i + 1]?.scan || report.history.length + 1) - entry.scan;
                          const title =
                            kinds[entry.kind] + " · #" + entry.scan + "–" + (entry.scan + count - 1);
                          return (
                            <button
                              key={entry.scan}
                              type="button"
                              aria-label={title}
                              title={title}
                              data-kind={entry.kind}
                              style={{ flex: count }}
                              onClick={() => setScan(entry.scan)}
                            />
                          );
                        })}
                        <i style={{ left: ((scan - 0.5) / report.history.length) * 100 + "%" }} />
                      </div>
                    </div>
                  );
                })}
                <small>
                  按扫描顺序显示。蓝色为申请，绿色为占用，橙色为等待，红色为逻辑冲突，斜纹表示缺测。点击区段定位起点。
                </small>
              </div>
              {report.hypothetical && (
                <p className="rr-warning">仅推迟分析中的释放时刻，保留原始反馈与动作。下钻显示原始记录。</p>
              )}
              {snapshot.cycle.length > 0 && (
                <strong className="rr-warning">
                  相互等待 · {snapshot.cycle.map(stationName).join("、")}
                </strong>
              )}
              {Object.entries(snapshot.resources).map(([name, r]) => (
                <div key={name} className="rr-zone">
                  <div className="rr-between">
                    <h3>
                      {name} · {kinds[r.kind]}
                    </h3>
                    <span>申请方　{r.requests.map(stationName).join("、") || "无"}</span>
                  </div>
                  {!!r.blocked.length && (
                    <p>
                      {r.blocked.map(stationName).join("、")}
                      {r.kind === "unknown" ? " 的释放依据不完整" : " 正在等待释放"}
                    </p>
                  )}
                  {r.kind === "conflict" && (
                    <p className="rr-warning">
                      多个实例同时满足声明的占用条件。需结合实际空间和现场证据核对干涉。
                    </p>
                  )}
                  {!!r.missing.length && (
                    <p>缺测 · {r.missing.map(stationName).join("、")}　无法确定是否释放</p>
                  )}
                  {!!r.released.length && <p>已释放 · {r.released.map(stationName).join("、")}</p>}
                  <div className="rr-members">{r.owners.map(feedback)}</div>
                </div>
              ))}
              {review && (
                <section className="rr-zone">
                  <h3>{review.eligible ? "离线证据齐全 · 待工程师复核" : "恢复核对未通过"}</h3>
                  <small>按声明的中断点和复核帧评估。未验证实际机械位置，未发送复位或续作指令。</small>
                  <p>
                    {outcomes[cp!.event]} · {review.owner === "host" ? "上位机指定" : "控制器记录"} ·{" "}
                    {stationName(review.station)} · 第 {review.point} 步
                  </p>
                  <p>
                    任务 {review.task ?? "未知"}　请求 {review.request || "未知"}　回执{" "}
                    {review.ack_scan ?? "未见"}　复位 {review.reset_scan ?? "未见"}
                  </p>
                  {review.reasons.map((r) => (
                    <p className="rr-warning" key={r}>
                      {r}
                    </p>
                  ))}
                  <details>
                    <summary>查看事件顺序</summary>
                    {review.events?.map((e, i) => (
                      <p key={i}>
                        {i + 1} ·{" "}
                        {
                          (
                            { pause: "中断", resume: "续作核对", cancel: "取消", ack: "回执" } as Record<
                              string,
                              string
                            >
                          )[e.kind]
                        }
                        　{e.task} / {e.request} / {e.instance} {e.point}　
                        {review.event_check?.blocked.find((b) => b.index === i + 1)?.reason}
                      </p>
                    ))}
                  </details>
                </section>
              )}
              <h3>占用变化 · 点击回看</h3>
              <div className="rr-events">
                {report.events.map((e, i) => (
                  <button
                    key={i}
                    data-kind={e.kind}
                    aria-pressed={e.scan === scan}
                    onClick={() => setScan(e.scan)}
                  >
                    #{e.scan} · {e.resource} · {kinds[e.kind]}
                    {e.cycle.length ? " · 相互等待" : ""}
                  </button>
                ))}
              </div>
              <details>
                <summary>沉淀为项目私有方法</summary>
                <form
                  className="rr-tools"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const fields = Object.fromEntries(new FormData(e.currentTarget));
                    void act(async () => {
                      const draft = await blueprintApi<Draft>(pid, "/resources/drafts", "POST", {
                        ...body,
                        ...fields,
                        expected_digest: report.digest,
                      });
                      inspect(draft);
                      rerun((n) => n + 1);
                      tell("已保存方法草案，待复核。");
                    });
                  }}
                >
                  <label>
                    方法名称
                    <input required name="title" maxLength={100} />
                  </label>
                  <label>
                    记录人
                    <input required name="author" maxLength={80} />
                  </label>
                  <label>
                    判断依据
                    <input required name="reason" maxLength={500} />
                  </label>
                  <button type="submit">保存资源方法草案</button>
                </form>
              </details>
            </>
          )}
          {!!options.drafts.length && (
            <div className="rr-tools">
              {options.drafts.map((d) => (
                <button
                  key={d.draft_id}
                  onClick={() => {
                    restore(d.definition.cases[0]);
                    inspect(d);
                  }}
                >
                  审查草案 · {d.definition.title} · {d.digest.slice(0, 8)}
                </button>
              ))}
            </div>
          )}
          {selectedDraft && (
            <div className="rr-zone">
              <strong>{selectedDraft.definition.title}</strong>
              <p>
                {selectedDraft.definition.author} · {selectedDraft.definition.diagnosis}
              </p>
              <p>批准前请重新运行本案例。批准后仍需从「需求与交接」显式锁定方法版本。</p>
              <button
                disabled={!report}
                onClick={() =>
                  void act(async () => {
                    await blueprintApi(pid, "/methods/approve", "POST", {
                      spec_hash: hash,
                      draft_id: selectedDraft.draft_id,
                      digest: selectedDraft.digest,
                      confirm: true,
                    });
                    inspect(undefined);
                    rerun((i) => i + 1);
                    tell("已批准为项目方法。请审查版本变更。");
                  })
                }
              >
                确认批准资源方法
              </button>
            </div>
          )}
        </fieldset>
      )}
      {working && <p role="status">正在核对…</p>}
      {msg && <p role="status">{msg}</p>}
      {error && (
        <p role="alert" className="rr-warning">
          {error}
        </p>
      )}
    </section>
  );
}
