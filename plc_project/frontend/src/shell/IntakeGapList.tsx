import { useEffect, useMemo, useState } from "react";
import type { IntakeGap } from "../state/stationWorkspace";

interface IntakeGapListProps {
  gaps: IntakeGap[];
  busy: boolean;
  llmUnconfigured: boolean;
  domainLabel: Record<string, string>;
  explain: (value: string) => string;
  onSubmit: (message: string, selectedOptions?: Record<string, string>) => void;
}

export function IntakeGapList({
  gaps,
  busy,
  llmUnconfigured,
  domainLabel,
  explain,
  onSubmit,
}: IntakeGapListProps) {
  const [draftAnswers, setDraftAnswers] = useState<Record<string, string>>({});
  const [customNotes, setCustomNotes] = useState<Record<string, string>>({});

  const gapsSignature = useMemo(
    () => gaps.map((g) => `${g.id}:${g.question}`).join("|"),
    [gaps],
  );

  useEffect(() => {
    setDraftAnswers({});
    setCustomNotes({});
  }, [gapsSignature]);

  if (gaps.length === 0) return null;

  const isMulti = gaps.length > 1;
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

  return (
    <div className="bp-clarify-list" aria-label="待细化的关键工艺逻辑">
      <div className="bp-gap-progress">
        {isMulti ? (
          <span>
            共 <strong>{gaps.length}</strong> 项待确认 · 已答{" "}
            <strong>
              {answeredCount}/{gaps.length}
            </strong>{" "}
            · 支持多题同时作答或随时提交刷新下一题
          </span>
        ) : (
          <span>当前关键追问 · 回答后将结合你的选择实时生成下一题</span>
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
            {gap.options.length > 0 ? (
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
                    placeholder="或直接输入具体 IO / 控制说明（如：双传感、带锁紧气缸、PLC控夹爪阀）"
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
                      提交并更新下一题
                    </button>
                  )}
                </div>
              </>
            ) : gap.id === "workflow" ? (
              <div className="bp-clarify-options">
                <button
                  type="button"
                  className="bp-opt-btn"
                  disabled={busy || llmUnconfigured}
                  onClick={() =>
                    onSubmit(
                      "请根据已确认的全部工艺要求自动修正当前工序结构冲突（对齐设备驱动、补全未参与动作的设备或清理冗余占位组），使工序预检通过。",
                      {},
                    )
                  }
                >
                  <strong>{busy ? "正在整理并修复工序…" : "自动整理并修复工序"}</strong>
                  <span>按已确认需求重新梳理内部设备动作与引脚占位</span>
                </button>
              </div>
            ) : null}
          </div>
        );
      })}

      {isMulti && (
        <div className="bp-gap-footer">
          <button
            type="button"
            className="bp-primary"
            disabled={busy || llmUnconfigured || answeredCount === 0}
            onClick={submitBatch}
          >
            {busy
              ? "正在根据回答实时更新下一题…"
              : `提交已选回答并实时更新下一题 (${answeredCount}/${gaps.length})`}
          </button>
          {answeredCount > 0 && (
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
