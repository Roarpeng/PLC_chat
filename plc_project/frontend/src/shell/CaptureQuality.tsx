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

export function CaptureQuality({ frame, onJump }: { frame?: Frame; onJump?: (scan: number) => void }) {
  if (!frame) return null;
  return (
    <>
      {Object.entries(frame.stations).map(([id, state]) => {
        const c = state.capture;
        if (!c) return null;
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
    </>
  );
}
