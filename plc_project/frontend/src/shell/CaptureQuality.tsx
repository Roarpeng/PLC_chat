import type { Frame } from "./deviceModel";

export type Capture = {
  step: number;
  complete: boolean;
  valid: boolean;
  interrupted: boolean;
  channels: string[];
  count: number;
  first_issue: Record<string, number>;
  unbound: string[];
};

export type CaptureSummaryRecord = {
  station: string;
  name?: string;
  step?: number;
  kind?: string;
  device?: string;
  driver?: string;
  channels?: string[];
  unbound?: string[];
  faults?: string[];
  legacy?: boolean;
  valid?: boolean;
  complete?: boolean;
  interrupted?: boolean;
  count?: number;
  thresholds?: Record<string, unknown>;
  warning?: string;
  warnings?: string[];
};

export function CaptureQuality({
  frame,
  summary,
  onJump,
}: {
  frame?: Frame;
  summary?: CaptureSummaryRecord[];
  onJump?: (scan: number) => void;
}) {
  const frameEntries = frame
    ? Object.entries(frame.stations).filter(([, state]) => Boolean(state.capture))
    : [];
  const summaryRows = summary?.filter(Boolean) || [];
  if (!frameEntries.length && !summaryRows.length) return null;

  return (
    <>
      {frameEntries.map(([id, state]) => {
        const c = state.capture!;
        const issues = Object.entries(c.first_issue);
        const bad = issues.length > 0 || c.interrupted;
        return (
          <section
            className="da-acquisition"
            key={id}
            data-state={bad ? "bad" : c.valid ? "ok" : "sampling"}
            aria-label="采集有效性"
          >
            <strong>
              {id} · 采集第 {c.step} 步
            </strong>
            <span>
              {c.interrupted ? "采集中断" : c.complete ? "采集窗口已结束" : "采集中"} · {c.count} 次扫描
            </span>
            <strong>
              {bad ? "数据无效 · 禁止作为测试结果" : c.valid ? "模拟数据齐全 · 未判定测试合格" : "尚未就绪"}
            </strong>
            {issues.map(([key, n]) => (
              <button key={key} disabled={!onJump} onClick={() => onJump?.(n)}>
                {key} · 首次异常 #{n} ↗
              </button>
            ))}
            {!!c.unbound.length && <small>现场仍待绑定 · {c.unbound.join("、")}</small>}
          </section>
        );
      })}
      {summaryRows.length > 0 && (
        <section className="da-acquisition" aria-label="采集与模拟量摘要">
          <strong>采集与模拟量采样核对 · {summaryRows.length} 项</strong>
          {summaryRows.map((row, idx) => {
            const channels = row.channels || [];
            const unbound = row.unbound || [];
            const faults = row.faults || [];
            const warnings = row.warnings || (row.warning ? [row.warning] : []);
            const hasWarning = row.legacy || row.interrupted || unbound.length > 0 || warnings.length > 0;
            return (
              <div
                key={`${row.station}:${row.step ?? row.device ?? idx}`}
                data-state={hasWarning ? "bad" : "ok"}
                style={{ marginTop: 6 }}
              >
                <strong>
                  {row.name || row.station}
                  {row.step != null ? ` · 第 ${row.step} 步` : ""}
                  {row.device ? ` · ${row.device}` : ""}
                  {row.driver ? ` (${row.driver})` : ""}
                </strong>
                <span>
                  {" "}
                  · {channels.length} 个通道 · {unbound.length} 个待绑
                  {row.legacy ? " · 旧版未分离数据有效性" : ""}
                  {row.count != null ? ` · ${row.count} 次采样` : ""}
                </span>
                {faults.length > 0 && <small> · 关联故障：{faults.join("、")}</small>}
                {unbound.length > 0 && <small className="da-warn"> · 待绑：{unbound.join("、")}</small>}
                {row.thresholds && Object.keys(row.thresholds).length > 0 && (
                  <small>
                    {" "}
                    · 阈值核对：
                    {Object.entries(row.thresholds)
                      .map(([k, v]) => `${k}=${String(v)}`)
                      .join(" / ")}
                  </small>
                )}
                {warnings.length > 0 && <small className="da-warn"> · {warnings.join("；")}</small>}
              </div>
            );
          })}
        </section>
      )}
    </>
  );
}
