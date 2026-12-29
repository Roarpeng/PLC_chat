import { useState } from "react";
import { blueprintApi, type CellReplay } from "../state/stationWorkspace";

export type ActionOption = {
  key: string;
  station: string;
  device: string;
  label: string;
  steps: number[];
};
type Finding = {
  key: string;
  zone: string;
  reason: string;
  type: string;
  station: string;
  step?: number;
};
type Verdict = {
  rows: Finding[];
  scan: number;
  actions: ActionOption[];
  evidence: string;
};
type Props = {
  pid: string;
  hash: string;
  record: { replay_id: string; length: number };
  options: ActionOption[];
  restart: boolean;
  name: (id: string) => string;
  jump: (sid: string, step: number, n: number) => Promise<void>;
  created: (r: CellReplay & { replay_id: string }) => void;
};
export function ModeReview({
  pid,
  hash,
  record,
  options,
  restart,
  name,
  jump,
  created,
}: Props) {
  const [scan, setScan] = useState("1"),
    [first, pick] = useState(""),
    [second, pair] = useState(""),
    [pending, setBusy] = useState(false);
  const [error, fail] = useState(""),
    [report, set] = useState<Verdict>();
  const n = Number(scan),
    valid = Number.isInteger(n) && n > 0 && n <= record.length;
  function clear() {
    set(undefined);
    fail("");
  }
  async function run(cut: boolean) {
    setBusy(true);
    clear();
    const payload = {
      spec_hash: hash,
      replay_id: record.replay_id,
      scan: n,
      actions: cut ? [] : [first, second].filter(Boolean),
      restart: cut,
    };
    try {
      if (cut)
        created(await blueprintApi(pid, "/resources/modes", "POST", payload));
      else
        set(
          await blueprintApi<Verdict>(pid, "/resources/modes", "POST", payload),
        );
    } catch (e) {
      fail(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  const select = (extra: boolean) => (
    <label>
      {extra ? "同时操作（可选）" : "拟手动动作"}
      <select
        aria-label={extra ? "第二个手动动作" : "拟手动动作"}
        value={extra ? second : first}
        onChange={(e) => {
          clear();
          (extra ? pair : pick)(e.target.value);
        }}
      >
        <option value="">{extra ? "无第二动作" : "选择元器件与动作"}</option>
        {options.map((a) => (
          <option
            key={a.key}
            value={a.key}
            disabled={(extra ? first : second) === a.key}
          >
            {a.label}
          </option>
        ))}
      </select>
    </label>
  );
  return (
    <details className="rr-zone mode-review">
      <summary>手动干涉与掉电演练</summary>
      <p>
        使用当前工程规则和所选原始扫描。仅推演，绝不发送设备命令。手动动作按所属设备的全部互斥区保守检查，未覆盖的机械空间需现场核查。
      </p>
      <fieldset disabled={pending}>
        <label>
          检查扫描（1–{record.length}）
          <input
            aria-label="模式分析扫描"
            type="number"
            value={scan}
            min={1}
            max={record.length}
            onChange={(e) => {
              setScan(e.target.value);
              clear();
            }}
          />
        </label>
        <div className="mode-pair">
          {select(false)}
          {select(true)}
        </div>
        {options.length === 0 && (
          <small>当前互斥区设备暂无可演练的手动动作，但仍可进行掉电复核推演。</small>
        )}
        <button
          type="button"
          disabled={!first || !valid}
          onClick={() => void run(false)}
        >
          检查手动干涉
        </button>
        {report && (
          <section aria-label="干涉核对结果">
            <strong>
              #{report.scan} ·{" "}
              {report.rows.length
                ? "发现 " + report.rows.length + " 项冲突或待核对条件"
                : "已声明范围内未见冲突，仍需现场确认"}
            </strong>
            {report.actions.map((a) => (
              <div key={a.key}>
                <p>
                  {a.device} · {a.label}
                </p>
                {report.rows
                  .filter((r) => r.key === a.key)
                  .map((r, i) => (
                    <div key={i} className="mode-row">
                      <strong>{r.zone}</strong>
                      <span>{r.reason}</span>
                      {r.step != null ? (
                        <button
                          type="button"
                          onClick={() =>
                            void jump(r.station, r.step!, report.scan).catch(
                              (e) => fail(String(e)),
                            )
                          }
                        >
                          {name(r.station)} · 第 {r.step} 步 ↗
                        </button>
                      ) : (
                        <span>{name(r.station)}</span>
                      )}
                    </div>
                  ))}
              </div>
            ))}
          </section>
        )}
        {restart ? (
          <>
            <p>
              假设在所选扫描结束后断电。丢弃任务与许可，使用后续原始反馈重新检查全部区域。演练另存到本版，不补造复核信号。
            </p>
            <button
              type="button"
              disabled={!valid || n >= record.length}
              title={record.length <= 1 ? "需要至少 2 次扫描才可推演断电后恢复" : undefined}
              onClick={() => void run(true)}
            >
              生成掉电演练回放
            </button>
          </>
        ) : (
          <p>本版尚未声明掉电复核策略，可在下方「将资源声明用于蓝图与 AF 工程」或第 ① 步补充。</p>
        )}
        {error && <p role="alert">{error}</p>}
      </fieldset>
    </details>
  );
}
