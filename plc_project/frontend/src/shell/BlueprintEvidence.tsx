import { useEffect, useState } from "react";
import { BlueprintTrial, type Trial } from "./BlueprintTrial";
import { CaptureQuality, type CaptureSummaryRecord } from "./CaptureQuality";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";

type Quote = {
  station: string;
  name: string;
  step: number;
  caption: string;
  quote: string;
  match_basis?: string;
  basis?: string;
  matched_keywords?: string[];
  objects?: {
    ref: string;
    provider: string;
    pins: { id: string; location: string; signals: { key: string; address: string }[] }[];
  }[];
};
type Pin = { scope: string; id: string; version: number; sha256: string };
type Decision = {
  id?: string;
  reason: string;
  owner: string;
  accepted: number[];
  blocked: { index: number; reason: string }[];
  pending: boolean;
  events: unknown[];
  station_capability_warning?: string | string[];
  warnings?: string[];
};
type PendingEntry = string | { label?: string; title?: string; detail?: string; reason?: string };

type Evidence = {
  resource_reviews?: {
    id: string;
    conflict: number | null;
    waiting: number | null;
    hypothetical: boolean;
    recovery?: { eligible: boolean } | null;
    scenario: { resources: { name: string }[] };
  }[];
  trials: Trial[];
  critical_omission_warnings?: string[];
  replays: { scenario_sha256: string; scenario_name?: string; replay_id: string }[];
  sampling?: CaptureSummaryRecord[];
  capture_quality?: CaptureSummaryRecord[];
  capture_records?: CaptureSummaryRecord[];
  changes: { id: string; fields: Record<string, unknown> }[];
  spec_hash: string;
  parent: string;
  source: string;
  methods: Pin[] | null;
  available: Pin[];
  origin?: string;
  decisions: Decision[];
  requirements: {
    text: string;
    matches: Quote[];
    choices: Record<string, string>;
    questions?: Record<string, string>;
  }[];
  quotes: Quote[];
  builds: { job_id: string; state: string }[];
  unbound: string[];
  pending: PendingEntry[];
};

function formatPendingEntry(item: PendingEntry): string {
  if (typeof item === "string") return item;
  const head = item.label || item.title || "待验收项";
  const tail = item.detail || item.reason;
  return tail ? `${head}（${tail}）` : head;
}

export function EvidenceVerdict({ result }: { result: Decision }) {
  const capWarning = result.station_capability_warning;
  const capWarnings = Array.isArray(capWarning)
    ? capWarning.filter(Boolean)
    : capWarning
      ? [capWarning]
      : [];
  const extraWarnings = result.warnings?.filter(Boolean) || [];
  const allWarnings = [...capWarnings, ...extraWarnings];

  return (
    <section>
      <strong>
        允许续作 {result.accepted.length} 次 · 拦截 {result.blocked.length} 条 ·{" "}
        {result.pending ? "请求待完成" : "无待处理请求"}
      </strong>
      {allWarnings.length > 0 && (
        <div className="bp-alert-banner" role="alert" style={{ marginTop: 6 }}>
          {allWarnings.map((w, idx) => (
            <div key={idx}>工站能力提醒：{w}</div>
          ))}
        </div>
      )}
      {result.blocked.map((row) => (
        <p key={row.index}>
          第 {row.index} 条 · {row.reason}
        </p>
      ))}
      {result.id && <p>已保存至当前版本 · {result.id.slice(0, 12)}</p>}
    </section>
  );
}

export function BlueprintEvidence({
  project,
  locate,
  pin,
}: {
  project: BlueprintRecord;
  locate: (s: string, n: number) => void;
  pin?: (expected: Pin[]) => void;
}) {
  const [data, show] = useState<Evidence>();
  const [samplingFallback, setSamplingFallback] = useState<CaptureSummaryRecord[]>([]);
  const [error, fail] = useState("");
  const [busy, run] = useState(false);
  const [owner, setOwner] = useState("");
  const [reason, setReason] = useState("");
  const [events, setEvents] = useState("");
  const [result, setResult] = useState<Decision>();
  const [refresh, update] = useState(0);
  const { project_id: pid, spec_hash: hash } = project;

  useEffect(() => {
    let cancel = false;
    setSamplingFallback([]);
    blueprintApi<Evidence>(pid, "/evidence?spec_hash=" + hash)
      .then((d) => {
        if (cancel) return;
        show(d);
        const inlineSampling = d.sampling || d.capture_quality || d.capture_records;
        if (!inlineSampling?.length) {
          blueprintApi<{ sampling?: CaptureSummaryRecord[] }>(pid, "/methods/review", "POST", {
            spec_hash: hash,
          })
            .then((mr) => {
              if (!cancel && Array.isArray(mr?.sampling) && mr.sampling.length > 0) {
                setSamplingFallback(mr.sampling);
              }
            })
            .catch(() => {
              // 离线单测未 mock /methods/review 时静默忽略
            });
        }
      })
      .catch((e) => {
        if (!cancel) fail(e.message);
      });
    return () => {
      cancel = true;
    };
  }, [pid, hash, refresh]);

  async function decision(save: boolean) {
    run(true);
    fail("");
    setResult(undefined);
    try {
      const patch = await blueprintApi<Decision>(pid, "/methods/decision", "POST", {
        spec_hash: hash,
        owner,
        reason,
        events: JSON.parse(events),
        save,
      });
      setResult(patch);
      if (save) update((n) => n + 1);
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally {
      run(false);
    }
  }

  const link = (q: Quote, i: number) => {
    const basis =
      q.match_basis ||
      q.basis ||
      (q.matched_keywords?.length ? `关键词：${q.matched_keywords.join("、")}` : "");
    return (
      <span key={i} style={{ display: "block", marginBlock: 6 }}>
        <button type="button" onClick={() => locate(q.station, q.step)}>
          {q.name} · 第 {q.step} 步 {q.caption}
        </button>
        {basis && (
          <span className="bp-badge" style={{ marginLeft: 8 }}>
            匹配依据：{basis}
          </span>
        )}
        {q.quote && (
          <span style={{ display: "block", marginTop: 2, color: "var(--bp-muted, #536779)" }}>
            原句引用：「{q.quote}」
          </span>
        )}
        {q.objects?.map((obj) => (
          <span key={obj.ref} style={{ display: "block", overflowWrap: "anywhere" }}>
            {obj.ref} · {obj.provider}
            {obj.pins.map((p) => (
              <span key={p.id}>
                　{p.id} {p.location}　
                {p.signals.map((s) => s.key + " " + (s.address || "待绑")).join("、")}
              </span>
            ))}
          </span>
        ))}
      </span>
    );
  };

  if (!data) return <p role="status">{error || "读取版本记录…"}</p>;

  const criticalTrials = (data.trials || []).filter(
    (t) => t.critical_omission || t.status === "需重测",
  );
  const captureRecords =
    (data.sampling && data.sampling.length > 0 && data.sampling) ||
    (data.capture_quality && data.capture_quality.length > 0 && data.capture_quality) ||
    (data.capture_records && data.capture_records.length > 0 && data.capture_records) ||
    samplingFallback;
  const pendingItems = (data.pending || []).map(formatPendingEntry);

  return (
    <section className="bp-delivery">
      <h2>交接记录 · {hash.slice(0, 12)}</h2>
      <p>
        {data.builds.length} 项构建记录 · {data.unbound.length} 个信号待绑 · {data.decisions.length}{" "}
        份续作判断
      </p>

      {pendingItems.length > 0 ? (
        <div className="bp-card" aria-label="动态待验收清单">
          <strong>另行验收（{pendingItems.length} 项）</strong>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
            {pendingItems.map((item, idx) => (
              <span key={idx} className="bp-badge">
                {item}
              </span>
            ))}
          </div>
        </div>
      ) : (
        <p className="bp-text-ok">另行验收：当前版本暂无待补验收项</p>
      )}

      {(criticalTrials.length > 0 || (data.critical_omission_warnings?.length ?? 0) > 0) && (
        <div className="bp-alert-banner" role="alert">
          <strong>关键遗漏活动告警（交接阻塞）</strong>
          {data.critical_omission_warnings?.map((w, i) => (
            <div key={`cw-${i}`}>{w}</div>
          ))}
          {criticalTrials.map((t) => (
            <div key={t.id}>
              {t.observer} · {t.exercise}（{t.status}）— {t.finding}
            </div>
          ))}
        </div>
      )}

      {captureRecords.length > 0 && <CaptureQuality summary={captureRecords} />}

      <details>
        <summary>资源与恢复记录 · {data.resource_reviews?.length || 0} 份</summary>
        {data.resource_reviews?.map((r) => (
          <p key={r.id}>
            {r.scenario.resources.map((s) => s.name).join("、")} · {r.hypothetical ? "释放假设" : "原始记录"}{" "}
            · 首次等待 {r.waiting ?? "未见"} · 首次冲突 {r.conflict ?? "未见"} ·{" "}
            {r.recovery ? (r.recovery.eligible ? "待工程师复核" : "恢复核对未通过") : "仅占用分析"}
          </p>
        ))}
      </details>
      <a
        download={"evidence-" + hash.slice(0, 12) + ".json"}
        href={"data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify(data, null, 2))}
      >
        导出本版本交接记录
      </a>
      <BlueprintTrial project={project} items={data.trials || []} reload={() => update((i) => i + 1)} />
      <details>
        <summary>回放证据 · {data.replays?.length || 0} 份</summary>
        {data.replays?.map((r) => (
          <p key={r.replay_id}>
            {r.scenario_name || r.replay_id.slice(0, 12)} · 输入指纹 {r.scenario_sha256?.slice(0, 12)}
          </p>
        ))}
      </details>
      <h3>需求与执行步骤</h3>
      {data.requirements.length ? (
        <>
          <p>
            {data.origin
              ? "来自 " + data.origin.slice(0, 12) + " 的原句和选项。"
              : "以下是项目现有访谈，未随历史快照冻结，仅供比对。"}
            引用只能证明出处，仍需核对动作逻辑。
          </p>
          {data.requirements.map((row, i) => (
            <details key={i} open={row.matches.length > 0}>
              <summary>
                {row.matches.length ? row.matches.length + " 个引用" : "待核对"} · {row.text}
              </summary>
              {Object.entries(row.questions || {}).map(([k, v]) => (
                <p key={k}>本轮追问 · {v}</p>
              ))}
              {Object.entries(row.choices || {}).map(([k, v]) => (
                <p key={k}>
                  {k} · {String(v)}
                </p>
              ))}
              {row.matches.map(link)}
            </details>
          ))}
        </>
      ) : (
        <p>此快照没有保存访谈原文。仅列出规格内保留的步骤引用。</p>
      )}
      <details>
        <summary>查看全部原句引用 · {data.quotes.length}</summary>
        {data.quotes.map((q, i) => (
          <div key={i}>{link(q, i)}</div>
        ))}
      </details>
      <h3>方法依赖</h3>
      {data.changes?.map((c) => (
        <details key={c.id}>
          <summary>{c.id} · 比较旧版与新版</summary>
          <pre style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(c.fields, null, 2)}</pre>
        </details>
      ))}
      {data.available.map((p) => {
        const old = data.methods?.find((x) => x.id === p.id && x.scope === p.scope);
        return (
          <p key={p.scope + p.id}>
            {p.id}　{old ? "v" + old.version : "未锁定"} → v{p.version}　<code>{p.sha256.slice(0, 12)}</code>
          </p>
        );
      })}
      {pin && JSON.stringify(data.methods) !== JSON.stringify(data.available) && (
        <button type="button" onClick={() => pin(data.available)}>
          预览方法版本变更
        </button>
      )}
      <h3>中断与续作核对</h3>
      <p>按任务号、请求号、工站实例和恢复步号检查事件。仅记录工程判断，不发送控制指令。</p>
      <div className="bp-method-filters">
        <label>
          恢复点来源
          <select
            disabled={busy}
            value={owner}
            onChange={(e) => {
              setOwner(e.target.value);
              setResult(undefined);
            }}
          >
            <option value="">请选择</option>
            <option value="host">上位机指定</option>
            <option value="controller">控制器记录</option>
          </select>
        </label>
        <label>
          判断依据
          <input
            disabled={busy}
            value={reason}
            onChange={(e) => {
              setReason(e.target.value);
              setResult(undefined);
            }}
          />
        </label>
      </div>
      <details>
        <summary>从实际步骤生成示例输入</summary>
        <p>示例任务和请求号可编辑。保存时请说明数据来源。</p>
        {project.project.stations
          .filter((st) => !st.reserved)
          .map((st) => (
            <label key={st.station}>
              {st.name}
              <select
                disabled={busy}
                value=""
                onChange={(e) => {
                  if (e.target.value === "") return;
                  const base = { task: "1", request: "1", instance: st.station },
                    point = e.target.value;
                  setEvents(
                    JSON.stringify(
                      [
                        { ...base, kind: "pause", point },
                        { ...base, kind: "ack" },
                        { ...base, kind: "resume", point },
                      ],
                      null,
                      2,
                    ),
                  );
                  setResult(undefined);
                }}
              >
                <option value="">选择恢复点</option>
                {st.steps.map((s) => (
                  <option key={s.step} value={s.step}>
                    {s.step} · {s.name}
                  </option>
                ))}
              </select>
            </label>
          ))}
      </details>
      <textarea
        style={{ width: "100%" }}
        rows={7}
        aria-label="任务事件"
        disabled={busy}
        value={events}
        onChange={(e) => {
          setEvents(e.target.value);
          setResult(undefined);
        }}
      />
      <button
        type="button"
        disabled={busy || !owner || !reason.trim() || !events.trim()}
        onClick={() => void decision(false)}
      >
        核对事件
      </button>
      {result && (
        <>
          <EvidenceVerdict result={result} />
          {!result.id && (
            <button type="button" disabled={busy} onClick={() => void decision(true)}>
              保存本次判断
            </button>
          )}
        </>
      )}
      {error && <p role="alert">{error}</p>}
      {data.decisions.map((d) => (
        <details key={d.id} open={Boolean(d.station_capability_warning)}>
          <summary>
            {d.owner === "host" ? "上位机指定" : "控制器记录"} · {d.reason}
          </summary>
          <EvidenceVerdict result={d} />
          <pre>{JSON.stringify(d.events, null, 2)}</pre>
        </details>
      ))}
    </section>
  );
}
