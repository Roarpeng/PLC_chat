import { useEffect, useRef, useState } from "react";
import type { ClarifyPayload } from "../state/stationWorkspace";

export function ProjectIllustration() {
  return (
    <svg className="bp-sketch" viewBox="0 0 360 170" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round">
      <defs>
        <pattern id="bp-dots" width="12" height="12" patternUnits="userSpaceOnUse">
          <circle cx="1" cy="1" r=".8" fill="currentColor" stroke="none" opacity=".23"/>
        </pattern>
      </defs>
      <rect width="360" height="170" fill="url(#bp-dots)" stroke="none" />
      <path d="M12 108 169 30 340 115 271 149 100 64" strokeDasharray="4 5" opacity=".6"/>
      {[0,1,2].map((n) => (
        <g key={n} transform={`translate(${20+n*105} ${74-n*10})`}>
          <path d="M0 22 43 0 86 22 86 32 43 54 0 32Z" fill="#e6effe" />
          <path d="M0 22 43 44 86 22M43 44v10" />
          <path d="M14 15V-10L43 -25 72 -10V15L43 30Z" fill="#f8fbff"/>
          <path d="M43 5 72 -10V15L43 30Z" fill={n===1?"currentColor":"#d1e1ff"} />
          <path d="M14 -10 43 5v25M22 0l12 6M22 6l12 6"/>
          <path d="M43 -43v12M37 -37h12" opacity=".55"/>
          <text x="43" y="75" fill="currentColor" stroke="none" textAnchor="middle" fontSize="11" fontFamily="Consolas,monospace">ST0{n+1}</text>
          {n<2 && <path d="M86 27h9V17h10m-4 -4 4 4 -4 4"/>}
        </g>
      ))}
    </svg>
  );
}

export function CapacityReview({
  data,
  busy,
  onScope,
  onLocate,
  onClose,
  onSubmitProposal,
}: {
  data: ClarifyPayload;
  busy: boolean;
  onScope: (choice: "position" | "tool") => void;
  onLocate: (station: string, step: number) => void;
  onClose: () => void;
  onSubmitProposal?: (prompt: string, scope: "position" | "tool" | "") => void;
}) {
  const review = data.review;
  const panel = useRef<HTMLElement>(null);
  const [selectedScope, setSelectedScope] = useState<"position" | "tool" | "">(review?.scope || "");
  const [note, setNote] = useState(data.understood_summary || "");

  useEffect(() => {
    setSelectedScope(review?.scope || "");
    setNote(data.understood_summary || "");
    panel.current?.scrollIntoView({ block: "nearest" });
  }, [review, data.understood_summary]);

  if (!review) return null;
  const step = review.step;
  const effectiveScope = (review.scope || selectedScope || "position") as "position" | "tool";

  function handleScopeSelect(choice: "position" | "tool") {
    setSelectedScope(choice);
    onScope(choice);
  }

  function handleSubmitFollowup() {
    const scope = effectiveScope;
    const summary = note.trim() || data.understood_summary || `${review!.station} 扩容`;
    const proposalText = `${summary}（扩展方案：${scope === "tool" ? "同时增加工具与识别码" : "只增加存放位置"}）`;
    if (onSubmitProposal) {
      onSubmitProposal(proposalText, scope);
      return;
    }
    onScope(scope);
  }

  return (
    <section ref={panel} className="bp-capacity" aria-label="工具位扩展核对">
      <div className="bp-split-line">
        <strong>{review.station} · 扩展前核对</strong>
        <span>仅核对 · 未改动工程</span>
      </div>
      <p className="bp-capacity__request">{data.understood_summary}</p>
      <dl>
        {review.findings.map((item) => (
          <div key={item.title}>
            <dt>{item.title}</dt>
            <dd>
              {item.detail}
              {step != null && item.title.includes("选位") && (
                <button
                  type="button"
                  style={{ marginLeft: 8 }}
                  onClick={() => onLocate(review.station, step)}
                >
                  定位第 {step} 步 ↗
                </button>
              )}
            </dd>
          </div>
        ))}
      </dl>
      <p aria-live="polite">{data.questions?.[0]}</p>
      <label style={{ display: "grid", gap: 4, marginBottom: 8 }}>
        <small>扩容约束补充（用于生成后续修改草案）</small>
        <input
          type="text"
          aria-label="扩容建议补充说明"
          disabled={busy}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="填写站号、选位规则或编码表确认结果"
        />
      </label>
      <div className="bp-capacity__actions">
        <button
          type="button"
          disabled={busy}
          aria-pressed={effectiveScope === "position" && Boolean(review.scope || selectedScope)}
          onClick={() => handleScopeSelect("position")}
        >
          只加存放位置
        </button>
        <button
          type="button"
          disabled={busy}
          aria-pressed={effectiveScope === "tool" && Boolean(review.scope || selectedScope)}
          onClick={() => handleScopeSelect("tool")}
        >
          同时增加工具
        </button>
        <button
          type="button"
          className="bp-primary"
          disabled={busy}
          onClick={handleSubmitFollowup}
        >
          提交扩容建议到对话
        </button>
        {step != null && (
          <button type="button" onClick={() => onLocate(review.station, step)}>
            查看第 {step} 步
          </button>
        )}
        <button type="button" disabled={busy} onClick={onClose}>
          结束核对
        </button>
      </div>
    </section>
  );
}
