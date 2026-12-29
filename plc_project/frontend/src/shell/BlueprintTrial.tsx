import { useState, type FormEvent } from "react";
import { blueprintApi, type BlueprintRecord } from "../state/stationWorkspace";

export type Trial = {
  id: string;
  exercise: string;
  observer: string;
  status: string;
  finding: string;
  duration_seconds: number;
  help_count: number;
  clarification_count: number;
  phase?: string;
  category?: string;
  critical_omission?: boolean;
  created_at?: string;
};

export function BlueprintTrial({
  project,
  items,
  reload,
}: {
  project: BlueprintRecord;
  items: Trial[];
  reload: () => void;
}) {
  const [busy, change] = useState(false);
  const [message, show] = useState("");
  const criticalItems = items.filter((row) => row.critical_omission || row.status === "需重测");

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const fields = Object.fromEntries(new FormData(form));
    change(true);
    show("");
    try {
      const record = await blueprintApi<Trial>(project.project_id, "/trials", "POST", {
        spec_hash: project.spec_hash,
        ...fields,
        duration_seconds: Number(fields.duration_seconds),
        help_count: Number(fields.help_count),
        clarification_count: Number(fields.clarification_count),
        critical_omission: fields.critical_omission === "yes",
      });
      show(record.status);
      reload();
      form.reset();
    } catch (err) {
      show(err instanceof Error ? err.message : String(err));
    } finally {
      change(false);
    }
  }
  return (
    <details open={criticalItems.length > 0}>
      <summary>
        独立交接演练 · {items.length} 份观察记录
        {criticalItems.length > 0 ? ` · ⚠ ${criticalItems.length} 项关键遗漏需重测` : ""}
      </summary>
      <p>由未参与设计的工程师独立操作。每个案例单独填写，关键判断遗漏时需重测。记录不代表现场签收。</p>
      {criticalItems.length > 0 && (
        <div className="bp-alert-banner" role="alert" style={{ marginBottom: 10 }}>
          <strong>存在 {criticalItems.length} 条关键遗漏（critical_omission）交接演练记录，需重测通过：</strong>
          {criticalItems.map((row) => (
            <div key={row.id}>
              {row.observer} · {row.exercise}（{row.status}）
            </div>
          ))}
        </div>
      )}
      {items.map((row) => {
        const isCritical = Boolean(row.critical_omission || row.status === "需重测");
        return (
          <p key={row.id} className={isCritical ? "da-warn" : undefined}>
            {isCritical && <span className="bp-pill bp-pill--danger" style={{ marginRight: 6 }}>关键遗漏 · 需重测</span>}
            {row.observer} · {row.exercise} · {row.status} · {row.duration_seconds} 秒 · 求助 {row.help_count}{" "}
            次 · 工艺确认 {row.clarification_count} 次
            <br />
            {row.finding}
          </p>
        );
      })}
      <form onSubmit={save}>
        <div className="bp-method-filters">
          <label>
            阶段
            <select name="phase">
              <option value="baseline">基线</option>
              <option value="method">方法反例</option>
              <option value="pilot">试点盲测</option>
              <option value="handover">版本交接</option>
            </select>
          </label>
          <label>
            观察人
            <input required name="observer" maxLength={80} />
          </label>
          <label>
            案例
            <input required name="exercise" maxLength={500} />
          </label>
          <label>
            耗时（秒）
            <input required type="number" min={1} max={86400} name="duration_seconds" />
          </label>
          <label>
            原作者干预次数
            <input required type="number" min={0} max={1000} name="help_count" />
          </label>
          <label>
            工艺确认次数
            <input required type="number" min={0} max={1000} name="clarification_count" />
          </label>
          <label>
            求助原因
            <select name="category">
              <option value="none">无</option>
              <option value="template">缺模板</option>
              <option value="question">缺追问</option>
              <option value="evidence">缺证据</option>
              <option value="tool">缺工具</option>
            </select>
          </label>
          <label>
            有无关键遗漏
            <select required name="critical_omission" defaultValue="">
              <option value="">请选择</option>
              <option value="yes">有，需重测</option>
              <option value="no">未发现</option>
            </select>
          </label>
        </div>
        <label>
          操作经过、判断与证据
          <textarea required maxLength={1000} name="finding" rows={3} style={{ width: "100%" }} />
        </label>
        <button disabled={busy}>保存观察记录</button>
        <span role="status">{message}</span>
      </form>
    </details>
  );
}
