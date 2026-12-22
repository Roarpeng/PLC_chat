import { useEffect, useMemo, useState } from "react";
import type { IntakeGap } from "../state/stationWorkspace";

interface IntakeGapListProps {
  gaps: IntakeGap[];
  busy: boolean;
  llmUnconfigured: boolean;
  domainLabel: Record<string, string>;
  explain: (value: string) => string;
  onSubmit: (message: string, selectedOptions?: Record<string, string>) => void;
  turnCount?: number;
  turnBudget?: number;
  interviewMode?: "guided" | "redescribe" | string;
}

const REDESCRIBE_TEMPLATE = [
  "工位与归属：",
  "正常动作顺序：",
  "互锁与防呆（双反馈/防抖/互斥）：",
  "异常与断点恢复（急停/超时/断线/重复任务）：",
].join("\n");

export function IntakeGapList({
  gaps,
  busy,
  llmUnconfigured,
  domainLabel,
  explain,
  onSubmit,
  turnCount = 0,
  turnBudget = 5,
  interviewMode = "guided",
}: IntakeGapListProps) {
  const [draftAnswers, setDraftAnswers] = useState<Record<string, string>>({});
  const [customNotes, setCustomNotes] = useState<Record<string, string>>({});
  const [manualRedescribe, setManualRedescribe] = useState(false);
  const [redescribeText, setRedescribeText] = useState("");

  const gapsSignature = useMemo(
    () => gaps.map((g) => `${g.id}:${g.question}`).join("|"),
    [gaps],
  );

  useEffect(() => {
    setDraftAnswers({});
    setCustomNotes({});
    setManualRedescribe(false);
  }, [gapsSignature]);

  if (gaps.length === 0) return null;

  const isMulti = gaps.length > 1;
  const hasOptionlessGap = gaps.some((g) => g.options.length === 0);
  const showRedescribe =
    manualRedescribe || interviewMode === "redescribe" || hasOptionlessGap;

  const mergedPayload: Record<string, string> = {};
  for (const gap of gaps) {
    const picked = (draftAnswers[gap.id] || "").trim();
    const note = (customNotes[gap.id] || "").trim();
    if (picked && note) {
      mergedPayload[gap.id] = `${picked}（补充：${note}）`;
    } else if (picked) {
      mergedPayload[gap.id] = picked;
    } else if (note) {
      mergedPayload[gap.id] = note;
    }
  }
  const answeredCount = Object.keys(mergedPayload).length;

  function handleOptionClick(gap: IntakeGap, value: string) {
    if (!isMulti) {
      const note = (customNotes[gap.id] || "").trim();
      onSubmit("", { [gap.id]: note ? `${value}（补充：${note}）` : value });
      return;
    }
    setDraftAnswers((prev) => {
      if (prev[gap.id] === value) {
        const next = { ...prev };
        delete next[gap.id];
        return next;
      }
      return { ...prev, [gap.id]: value };
    });
  }

  function submitBatch() {
    if (answeredCount === 0 || busy || llmUnconfigured) return;
    onSubmit("", mergedPayload);
  }

  function submitRedescribe() {
    const text = redescribeText.trim();
    if (!text || busy || llmUnconfigured) return;
    onSubmit(
      `[工位运行逻辑完整重写，请以此覆盖早期冲突条件]\n${text}`,
      {},
    );
    setRedescribeText("");
  }

  const displayRound = Math.min(turnCount + 1, turnBudget);

  return (
    <div className="bp-clarify-list" aria-label="待细化的关键工艺逻辑">
      <div className="bp-gap-progress">
        {showRedescribe ? (
          <span>
            {interviewMode === "redescribe"
              ? `已追问 ${turnCount} 轮 · 请一次性描述具体工位运行逻辑，不再冗长逐题追问`
              : "直接用一段话描述工位运行逻辑，提交后以最新说明为准"}
          </span>
        ) : isMulti ? (
          <span>
            第 <strong>{displayRound}/{turnBudget}</strong> 轮 · 共{" "}
            <strong>{gaps.length}</strong> 项待确认 · 已答{" "}
            <strong>
              {answeredCount}/{gaps.length}
            </strong>
          </span>
        ) : (
          <span>
            第 <strong>{displayRound}/{turnBudget}</strong> 轮关键追问 · 选一项即可刷新下一问
          </span>
        )}
      </div>

      {gaps.map((gap, index) => {
        const selectedVal = draftAnswers[gap.id] || "";
        const noteVal = customNotes[gap.id] || "";
        return (
          <div key={gap.id} className="bp-gap-card">
            <div className="bp-gap-card__head">
              <span className="bp-eyebrow">{domainLabel[gap.domain] || gap.domain}</span>
              {isMulti && (
                <span className="bp-badge">
                  问题 {index + 1}/{gaps.length}
                  {mergedPayload[gap.id] ? " · 已选" : ""}
                </span>
              )}
            </div>
            <p>{explain(gap.question)}</p>
            {gap.reason && (
              <div className="bp-muted" style={{ marginBottom: 6 }}>
                {explain(gap.reason)}
              </div>
            )}
            {!showRedescribe && gap.options.length > 0 && (
              <>
                <div className="bp-clarify-options">
                  {gap.options.map((opt) => {
                    const isSelected = selectedVal === opt.value;
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        className={`bp-opt-btn${isSelected ? " is-selected" : ""}`}
                        aria-pressed={isMulti ? isSelected : undefined}
                        disabled={busy || llmUnconfigured}
                        onClick={() => handleOptionClick(gap, opt.value)}
                      >
                        <strong>{explain(opt.label)}</strong>
                        {explain(opt.value) !== explain(opt.label) && (
                          <span>{explain(opt.value)}</span>
                        )}
                      </button>
                    );
                  })}
                </div>
                <div className="bp-gap-custom-row">
                  <input
                    type="text"
                    className="bp-gap-custom-input"
                    aria-label={`${gap.question} 补充说明`}
                    placeholder="或直接输入补充（如：单路在位光电、双传感防矛盾、带常闭防尘盖）"
                    disabled={busy || llmUnconfigured}
                    value={noteVal}
                    onChange={(e) =>
                      setCustomNotes((prev) => ({ ...prev, [gap.id]: e.target.value }))
                    }
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.nativeEvent.isComposing && noteVal.trim()) {
                        e.preventDefault();
                        if (isMulti) submitBatch();
                        else onSubmit("", { [gap.id]: noteVal.trim() });
                      }
                    }}
                  />
                  {!isMulti && noteVal.trim() && (
                    <button
                      type="button"
                      className="bp-primary"
                      disabled={busy || llmUnconfigured}
                      onClick={() => onSubmit("", { [gap.id]: noteVal.trim() })}
                    >
                      提交
                    </button>
                  )}
                </div>
              </>
            )}
          </div>
        );
      })}

      {showRedescribe ? (
        <div className="bp-gap-card" aria-label="一次性描述工位运行逻辑">
          <div className="bp-gap-card__head">
            <span className="bp-eyebrow">完整逻辑直填</span>
            <button
              type="button"
              className="bp-chip-btn"
              disabled={busy}
              onClick={() => setRedescribeText(REDESCRIBE_TEMPLATE)}
            >
              填入速写模板
            </button>
          </div>
          <textarea
            className="bp-gap-custom-input"
            rows={5}
            style={{ width: "100%", resize: "vertical", marginTop: 6, padding: "8px 10px" }}
            aria-label="重新描述具体工位运行逻辑"
            placeholder="请一次性写清：1) 有哪几个工位与专属规则；2) 正常动作顺序与到位条件；3) 互锁/双反馈防呆；4) 急停/断电/超时如何恢复（Ctrl+Enter 提交）"
            disabled={busy || llmUnconfigured}
            value={redescribeText}
            onChange={(e) => setRedescribeText(e.target.value)}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !e.nativeEvent.isComposing) {
                e.preventDefault();
                submitRedescribe();
              }
            }}
          />
          <div className="bp-gap-footer" style={{ marginTop: 8 }}>
            <button
              type="button"
              className="bp-primary"
              disabled={busy || llmUnconfigured || !redescribeText.trim()}
              onClick={submitRedescribe}
            >
              {busy ? "正在按最新描述重算…" : "提交完整工位逻辑"}
            </button>
            {manualRedescribe && !hasOptionlessGap && (
              <button
                type="button"
                className="bp-chip-btn"
                disabled={busy}
                onClick={() => setManualRedescribe(false)}
              >
                返回选项追问
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className="bp-gap-footer">
          {isMulti && (
            <button
              type="button"
              className="bp-primary"
              disabled={busy || llmUnconfigured || answeredCount === 0}
              onClick={submitBatch}
            >
              {busy
                ? "正在根据回答更新下一题…"
                : `提交已选回答 (${answeredCount}/${gaps.length})`}
            </button>
          )}
          <button
            type="button"
            className="bp-chip-btn"
            disabled={busy || llmUnconfigured}
            onClick={() => setManualRedescribe(true)}
          >
            不用逐题问了，我直接描述工位逻辑
          </button>
          {isMulti && answeredCount > 0 && (
            <button
              type="button"
              className="bp-chip-btn"
              disabled={busy}
              onClick={() => {
                setDraftAnswers({});
                setCustomNotes({});
              }}
            >
              清空重选
            </button>
          )}
        </div>
      )}
    </div>
  );
}
