import { useState } from "react";
import {
  commitCraftDraft,
  patchIntakeDraft,
  suggestIntakeNodes,
  type CraftDraft,
  type CraftDraftFlow,
  type CraftDraftFlowStep,
  type IntakeSession,
  type SuggestNodesResult,
} from "../state/stationWorkspace";

interface CraftDraftBoardProps {
  projectId: string;
  draft: CraftDraft | null | undefined;
  busy: boolean;
  onSessionChange?: (session: IntakeSession) => void;
  onDraftCommitted?: (specHash: string) => Promise<void> | void;
  onError?: (msg: string) => void;
}

const STATUS_META: Record<string, { text: string; cls: string; next: "pending" | "assumed" | "confirmed" }> = {
  confirmed: { text: "已确认", cls: "bp-pill--ok", next: "pending" },
  assumed: { text: "默认假设", cls: "bp-pill--warn", next: "confirmed" },
  pending: { text: "待确认", cls: "bp-pill--err", next: "assumed" },
};

const KIND_LABEL: Record<string, string> = {
  check: "检测",
  actuate: "执行",
  robot: "机器人",
  interlock: "互锁",
  delay: "延时",
  fault: "异常",
  process: "动作",
};

const FALLBACK_STD_NODES: CraftDraftFlowStep[] = [
  { id: "std_arrive", kind: "check", label: "到位确认", device_hint: "到位传感器", condition: "到位=1", stable_ms: 200, timeout_ms: 5000, on_fail: "alarm" },
  { id: "std_dual", kind: "check", label: "双反馈防矛盾检测", device_hint: "双到位传感器", condition: "伸出=1且缩回=0", stable_ms: 200, timeout_ms: 5000, on_fail: "alarm" },
  { id: "std_tool_id", kind: "check", label: "ToolID 核验", device_hint: "工具识别", condition: "ToolID=TaskToolNo", stable_ms: 150, timeout_ms: 3000, on_fail: "alarm" },
  { id: "std_cyl_ext", kind: "actuate", label: "保护气缸伸出", device_hint: "保护气缸", condition: "伸出输出=1", timeout_ms: 5000, on_fail: "alarm" },
  { id: "std_cyl_ret", kind: "actuate", label: "保护气缸缩回", device_hint: "保护气缸", condition: "缩回输出=1", timeout_ms: 5000, on_fail: "alarm" },
  { id: "std_zone", kind: "interlock", label: "申请并锁定共享干涉区", device_hint: "干涉区仲裁", condition: "ZoneClear=1", timeout_ms: 10000, on_fail: "hold" },
  { id: "std_delay", kind: "delay", label: "稳定延时保持", device_hint: "定时器", condition: "保持 200ms", stable_ms: 200, timeout_ms: 200, on_fail: "skip" },
  { id: "std_fault", kind: "fault", label: "异常报警并人工复位", device_hint: "报警管理", condition: "SS_CC_PP", on_fail: "hold" },
];

export function CraftDraftBoard({
  projectId,
  draft,
  busy,
  onSessionChange,
  onDraftCommitted,
  onError,
}: CraftDraftBoardProps) {
  const [saving, setSaving] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [newStationName, setNewStationName] = useState("");
  const [arrowInput, setArrowInput] = useState("");
  const [undoStack, setUndoStack] = useState<CraftDraftFlow[][]>([]);
  const [redoStack, setRedoStack] = useState<CraftDraftFlow[][]>([]);
  const [selected, setSelected] = useState<{ flowId: string; stepId: string } | null>(null);
  const [insertSlot, setInsertSlot] = useState<{ flowId: string; index: number } | null>(null);
  const [insertTab, setInsertTab] = useState<"std" | "nl">("std");
  const [nlText, setNlText] = useState("");
  const [nlBusy, setNlBusy] = useState(false);
  const [previewResult, setPreviewResult] = useState<SuggestNodesResult | null>(null);

  if (!draft) return null;

  const stdNodes = (draft.standard_nodes && draft.standard_nodes.length > 0) ? draft.standard_nodes : FALLBACK_STD_NODES;
  const hints = draft.hints || [];

  async function savePatch(patch: Record<string, unknown>) {
    if (!projectId || saving) return;
    setSaving(true);
    try {
      const res = await patchIntakeDraft(projectId, patch);
      onSessionChange?.(res.session);
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  function mutateFlows(nextFlows: CraftDraftFlow[], recordUndo = true) {
    if (!draft) return;
    if (recordUndo) {
      setUndoStack((prev) => [...prev.slice(-19), draft.flows]);
      setRedoStack([]);
    }
    void savePatch({ flows: nextFlows });
  }

  function handleUndo() {
    if (!draft || undoStack.length === 0) return;
    const previous = undoStack[undoStack.length - 1];
    setUndoStack((prev) => prev.slice(0, -1));
    setRedoStack((prev) => [...prev.slice(-19), draft.flows]);
    void savePatch({ flows: previous });
  }

  function handleRedo() {
    if (!draft || redoStack.length === 0) return;
    const next = redoStack[redoStack.length - 1];
    setRedoStack((prev) => prev.slice(0, -1));
    setUndoStack((prev) => [...prev.slice(-19), draft.flows]);
    void savePatch({ flows: next });
  }

  function insertNodesAt(flowId: string, index: number, nodes: CraftDraftFlowStep[]) {
    if (!draft || nodes.length === 0) return;
    const stamped = nodes.map((n, i) => ({
      ...n,
      id: `n_${Date.now().toString(36)}_${i}_${Math.random().toString(36).slice(2, 5)}`,
    }));
    const nextFlows = draft.flows.map((fl) => {
      if (fl.id !== flowId) return fl;
      const copy = [...fl.steps];
      copy.splice(Math.max(0, Math.min(index, copy.length)), 0, ...stamped);
      return { ...fl, steps: copy };
    });
    mutateFlows(nextFlows);
    setInsertSlot(null);
    setPreviewResult(null);
    setNlText("");
  }

  function updateStepField(flowId: string, stepId: string, patch: Partial<CraftDraftFlowStep>) {
    if (!draft) return;
    const nextFlows = draft.flows.map((fl) =>
      fl.id === flowId
        ? { ...fl, steps: fl.steps.map((st) => (st.id === stepId ? { ...st, ...patch } : st)) }
        : fl,
    );
    mutateFlows(nextFlows);
  }

  function moveStep(flowId: string, stepId: string, delta: -1 | 1) {
    if (!draft) return;
    const nextFlows = draft.flows.map((fl) => {
      if (fl.id !== flowId) return fl;
      const idx = fl.steps.findIndex((s) => s.id === stepId);
      const target = idx + delta;
      if (idx < 0 || target < 0 || target >= fl.steps.length) return fl;
      const copy = [...fl.steps];
      const [item] = copy.splice(idx, 1);
      copy.splice(target, 0, item);
      return { ...fl, steps: copy };
    });
    mutateFlows(nextFlows);
  }

  function duplicateStep(flowId: string, step: CraftDraftFlowStep) {
    if (!draft) return;
    const fl = draft.flows.find((f) => f.id === flowId);
    if (!fl) return;
    const idx = fl.steps.findIndex((s) => s.id === step.id);
    if (idx >= 0) insertNodesAt(flowId, idx + 1, [{ ...step, label: `${step.label}(副本)` }]);
  }

  function removeStep(flowId: string, stepId: string) {
    if (!draft) return;
    mutateFlows(
      draft.flows.map((fl) =>
        fl.id === flowId ? { ...fl, steps: fl.steps.filter((st) => st.id !== stepId) } : fl,
      ),
    );
    if (selected?.flowId === flowId && selected?.stepId === stepId) setSelected(null);
  }

  async function runSuggestNodes() {
    if (!insertSlot || !nlText.trim() || nlBusy || !draft) return;
    const fl = draft.flows.find((f) => f.id === insertSlot.flowId);
    const prevLabel = fl?.steps[insertSlot.index - 1]?.label || "";
    const nextLabel = fl?.steps[insertSlot.index]?.label || "";
    setNlBusy(true);
    try {
      const res = await suggestIntakeNodes(projectId, nlText.trim(), prevLabel, nextLabel);
      setPreviewResult(res);
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err));
    } finally {
      setNlBusy(false);
    }
  }

  async function handleCommitToCanvas() {
    if (!projectId || committing) return;
    setCommitting(true);
    try {
      const res = await commitCraftDraft(projectId);
      await onDraftCommitted?.(res.spec_hash);
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err));
    } finally {
      setCommitting(false);
    }
  }

  const selectedFlow = selected ? draft.flows.find((f) => f.id === selected.flowId) : undefined;
  const selectedStep = selectedFlow?.steps.find((s) => s.id === selected?.stepId);
  const totalSteps = draft.flows.reduce((sum, f) => sum + f.steps.length, 0);

  return (
    <section className="bp-craft-board" aria-label="活的工艺草稿白板">
      <div className="bp-craft-board__head">
        <div>
          <span className="bp-eyebrow">实时工艺白板 · 缝隙 + 快插 / 局部 AI 预览</span>
          <h3>结构化动作流草稿（确定后直转第 ② 步蓝图画布）</h3>
        </div>
        <div className="bp-chip-row">
          <button type="button" className="bp-chip-btn" disabled={undoStack.length === 0 || saving} onClick={handleUndo}>
            撤销
          </button>
          <button type="button" className="bp-chip-btn" disabled={redoStack.length === 0 || saving} onClick={handleRedo}>
            重做
          </button>
          {saving && <span className="bp-badge">保存中…</span>}
        </div>
      </div>

      {draft.warnings.length > 0 && (
        <div className="bp-craft-warn" role="status">
          <strong>软提示（不阻塞编辑与直转蓝图）</strong>
          <ul>{draft.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
        </div>
      )}

      {/* 1. Stations */}
      <div className="bp-craft-sec">
        <div className="bp-craft-sec__title">
          <strong>1. 工位与角色</strong>
          <span className="bp-muted">{draft.stations.length} 类工位</span>
        </div>
        <div className="bp-craft-stations">
          {draft.stations.map((st) => (
            <div key={st.id} className="bp-craft-station-chip">
              <strong>{st.name}</strong>
              <code className="bp-mono-tag">{st.id}</code>
              <span className="bp-badge">×{st.count}</span>
              <button type="button" className="bp-mini-btn" aria-label={`减少${st.name}数量`} onClick={() => void savePatch({ stations: draft.stations.map((x) => (x.id === st.id ? { ...x, count: Math.max(1, x.count - 1) } : x)) })}>−</button>
              <button type="button" className="bp-mini-btn" aria-label={`增加${st.name}数量`} onClick={() => void savePatch({ stations: draft.stations.map((x) => (x.id === st.id ? { ...x, count: Math.min(16, x.count + 1) } : x)) })}>+</button>
              <button type="button" className="bp-mini-btn" aria-label={`删除${st.name}`} onClick={() => void savePatch({ stations: draft.stations.filter((x) => x.id !== st.id) })}>×</button>
            </div>
          ))}
        </div>
        <div className="bp-craft-inline-add">
          <input
            type="text"
            className="bp-gap-custom-input"
            placeholder="新增工位名称（如：工具休息工位、KUKA作业位）"
            value={newStationName}
            onChange={(e) => setNewStationName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing && newStationName.trim()) {
                e.preventDefault();
                const name = newStationName.trim();
                setNewStationName("");
                void savePatch({
                  stations: [
                    ...draft.stations,
                    { id: `ST${String(draft.stations.length + 1).padStart(2, "0")}`, name, count: 1, role: "station", devices: [], exclusive_note: "" },
                  ],
                });
              }
            }}
          />
          <button
            type="button"
            className="bp-chip-btn"
            disabled={!newStationName.trim() || saving}
            onClick={() => {
              const name = newStationName.trim();
              setNewStationName("");
              void savePatch({
                stations: [
                  ...draft.stations,
                  { id: `ST${String(draft.stations.length + 1).padStart(2, "0")}`, name, count: 1, role: "station", devices: [], exclusive_note: "" },
                ],
              });
            }}
          >
            + 添加工位
          </button>
        </div>
      </div>

      {/* 2. Interactive Flow Lanes with Gap '+' Insert */}
      <div className="bp-craft-sec">
        <div className="bp-craft-sec__title">
          <strong>2. 动作流节点（共 {totalSteps} 步）</strong>
          <span className="bp-muted">点缝隙 + 快插或一句话生成 · 点节点改条件/防抖/超时</span>
        </div>

        <div className="bp-craft-flows">
          {draft.flows.map((flow) => {
            const flowHints = hints.filter((h) => h.flow_id === flow.id);
            const activeInsertHere = insertSlot?.flowId === flow.id;
            return (
              <div key={flow.id} className="bp-craft-flow-row">
                <span className="bp-craft-flow-title">{flow.title}</span>
                <div className="bp-craft-flow-steps">
                  <button
                    type="button"
                    className={`bp-gap-plus${activeInsertHere && insertSlot.index === 0 ? " is-active" : ""}`}
                    title="在开头插入节点"
                    aria-label={`在${flow.title}开头插入节点`}
                    onClick={() => { setInsertSlot({ flowId: flow.id, index: 0 }); setPreviewResult(null); }}
                  >
                    +
                  </button>
                  {flow.steps.map((step, idx) => {
                    const isSel = selected?.flowId === flow.id && selected?.stepId === step.id;
                    return (
                      <span key={step.id} className={`bp-flow-chip is-${step.kind}${isSel ? " is-selected" : ""}`}>
                        <button
                          type="button"
                          className="bp-flow-chip-btn"
                          title={step.condition || "点击编辑节点属性"}
                          onClick={() => setSelected(isSel ? null : { flowId: flow.id, stepId: step.id })}
                        >
                          <small>{KIND_LABEL[step.kind] || "动作"}</small>
                          <span>{step.label}</span>
                          {step.condition && <em className="bp-flow-chip-cond">{step.condition}</em>}
                        </button>
                        <button
                          type="button"
                          className={`bp-gap-plus${activeInsertHere && insertSlot.index === idx + 1 ? " is-active" : ""}`}
                          title={`在「${step.label}」后插入节点`}
                          aria-label={`在${step.label}后插入节点`}
                          onClick={() => { setInsertSlot({ flowId: flow.id, index: idx + 1 }); setPreviewResult(null); }}
                        >
                          +
                        </button>
                      </span>
                    );
                  })}
                </div>

                {/* Inline soft hints */}
                {flowHints.length > 0 && (
                  <div className="bp-hint-strip">
                    {flowHints.map((h, hi) => (
                      <button
                        key={hi}
                        type="button"
                        className="bp-hint-chip"
                        onClick={() => insertNodesAt(h.flow_id, h.insert_after + 1, [h.suggested_node])}
                      >
                        💡 {h.message} · 一键补插
                      </button>
                    ))}
                  </div>
                )}

                {/* Gap Insert Popover (Option A: Preview before insert!) */}
                {activeInsertHere && insertSlot && (
                  <div className="bp-insert-popover" role="dialog" aria-label="插入动作流节点">
                    <div className="bp-insert-popover__head">
                      <div className="bp-chip-row">
                        <button type="button" className={`bp-chip-btn${insertTab === "std" ? " is-active" : ""}`} onClick={() => setInsertTab("std")}>
                          标准快插 (0ms)
                        </button>
                        <button type="button" className={`bp-chip-btn${insertTab === "nl" ? " is-active" : ""}`} onClick={() => setInsertTab("nl")}>
                          一句话生成 (先预览再插入)
                        </button>
                      </div>
                      <button type="button" className="bp-mini-btn" aria-label="关闭插入面板" onClick={() => { setInsertSlot(null); setPreviewResult(null); }}>
                        ×
                      </button>
                    </div>

                    {insertTab === "std" ? (
                      <div className="bp-std-node-grid">
                        {stdNodes.map((sn) => (
                          <button
                            key={sn.id}
                            type="button"
                            className={`bp-std-node-btn is-${sn.kind}`}
                            onClick={() => insertNodesAt(insertSlot.flowId, insertSlot.index, [sn])}
                          >
                            <small>{KIND_LABEL[sn.kind] || "动作"}</small>
                            <strong>{sn.label}</strong>
                          </button>
                        ))}
                      </div>
                    ) : (
                      <div>
                        <div className="bp-craft-inline-add">
                          <input
                            type="text"
                            className="bp-gap-custom-input"
                            placeholder="例如：这里加工具ID核验，防抖150ms，超时3s报警"
                            value={nlText}
                            onChange={(e) => setNlText(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                                e.preventDefault();
                                void runSuggestNodes();
                              }
                            }}
                          />
                          <button type="button" className="bp-primary" disabled={!nlText.trim() || nlBusy} onClick={() => void runSuggestNodes()}>
                            {nlBusy ? "生成中…" : "生成预览"}
                          </button>
                        </div>
                        {previewResult && (
                          <div className="bp-preview-insert-box">
                            <div className="bp-muted" style={{ fontSize: 12, marginBottom: 6 }}>
                              {previewResult.notice}
                            </div>
                            <div className="bp-craft-flow-steps" style={{ marginBottom: 8 }}>
                              {previewResult.nodes.map((pn, pi) => (
                                <span key={pi} className={`bp-preview-node-chip is-${pn.kind}`}>
                                  <small>{KIND_LABEL[pn.kind] || "动作"}</small>
                                  <strong>{pn.label}</strong>
                                  {pn.condition && <em>{pn.condition}</em>}
                                  {pn.stable_ms ? <span>{pn.stable_ms}ms</span> : null}
                                </span>
                              ))}
                            </div>
                            <div className="bp-chip-row">
                              <button
                                type="button"
                                className="bp-primary"
                                disabled={previewResult.nodes.length === 0}
                                onClick={() => insertNodesAt(insertSlot.flowId, insertSlot.index, previewResult.nodes)}
                              >
                                确认插入此处
                              </button>
                              <button type="button" className="bp-chip-btn" onClick={() => setPreviewResult(null)}>
                                取消
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {/* 5-Slot Compact Node Inspector */}
                {selectedStep && selectedFlow?.id === flow.id && (
                  <div className="bp-node-inspector" aria-label="节点属性编辑器">
                    <div className="bp-node-inspector__head">
                      <strong>节点属性：{selectedStep.label}</strong>
                      <div className="bp-chip-row">
                        <button type="button" className="bp-mini-btn" title="前移" onClick={() => moveStep(flow.id, selectedStep.id, -1)}>←</button>
                        <button type="button" className="bp-mini-btn" title="后移" onClick={() => moveStep(flow.id, selectedStep.id, 1)}>→</button>
                        <button type="button" className="bp-chip-btn" onClick={() => duplicateStep(flow.id, selectedStep)}>复制</button>
                        <button type="button" className="bp-chip-btn" style={{ color: "#b91c1c" }} onClick={() => removeStep(flow.id, selectedStep.id)}>删除</button>
                      </div>
                    </div>
                    <div className="bp-node-inspector__grid">
                      <label>
                        <span>类型</span>
                        <select value={selectedStep.kind} onChange={(e) => updateStepField(flow.id, selectedStep.id, { kind: e.target.value })}>
                          {Object.entries(KIND_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                        </select>
                      </label>
                      <label>
                        <span>名称</span>
                        <input value={selectedStep.label} onChange={(e) => updateStepField(flow.id, selectedStep.id, { label: e.target.value })} />
                      </label>
                      <label>
                        <span>器件提示</span>
                        <input value={selectedStep.device_hint || ""} onChange={(e) => updateStepField(flow.id, selectedStep.id, { device_hint: e.target.value })} />
                      </label>
                      <label>
                        <span>条件 / 动作</span>
                        <input value={selectedStep.condition || ""} onChange={(e) => updateStepField(flow.id, selectedStep.id, { condition: e.target.value })} />
                      </label>
                      <label>
                        <span>防抖 (ms)</span>
                        <input type="number" min={0} step={50} value={selectedStep.stable_ms ?? ""} onChange={(e) => updateStepField(flow.id, selectedStep.id, { stable_ms: e.target.value === "" ? null : Number(e.target.value) })} />
                      </label>
                      <label>
                        <span>超时 (ms)</span>
                        <input type="number" min={100} step={500} value={selectedStep.timeout_ms ?? ""} onChange={(e) => updateStepField(flow.id, selectedStep.id, { timeout_ms: e.target.value === "" ? null : Number(e.target.value) })} />
                      </label>
                      <label>
                        <span>失败去向</span>
                        <select value={selectedStep.on_fail || "alarm"} onChange={(e) => updateStepField(flow.id, selectedStep.id, { on_fail: e.target.value })}>
                          <option value="alarm">报警停机</option>
                          <option value="hold">暂停等人工</option>
                          <option value="retry">重试</option>
                          <option value="skip">跳过</option>
                        </select>
                      </label>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <div className="bp-craft-inline-add" style={{ marginTop: 8 }}>
          <textarea
            rows={2}
            className="bp-gap-custom-input"
            style={{ width: "100%", padding: "6px 8px" }}
            placeholder="整条重写粘贴：请求取工具 -> 检测是否有工具 -> 有工具 -> 保护气缸伸出 -> 伸出到位 -> 机器人移动"
            value={arrowInput}
            onChange={(e) => setArrowInput(e.target.value)}
          />
          <button
            type="button"
            className="bp-chip-btn"
            disabled={!arrowInput.trim() || saving}
            onClick={() => {
              const txt = arrowInput.trim();
              setArrowInput("");
              void savePatch({ parse_flow_text: txt });
            }}
          >
            0ms 拆解整条
          </button>
        </div>
      </div>

      {/* 3. Interlocks */}
      <div className="bp-craft-sec">
        <div className="bp-craft-sec__title">
          <strong>3. 互锁与防呆清单</strong>
          <span className="bp-muted">点击切换：待确认 → 默认假设 → 已确认</span>
        </div>
        <div className="bp-craft-interlocks">
          {draft.interlocks.map((item) => {
            const meta = STATUS_META[item.status] || STATUS_META.pending;
            return (
              <button
                key={item.id}
                type="button"
                className="bp-craft-il-row"
                onClick={() =>
                  void savePatch({
                    interlocks: draft.interlocks.map((x) =>
                      x.id === item.id ? { ...x, status: meta.next } : x,
                    ),
                  })
                }
              >
                <span className={`bp-pill ${meta.cls}`}>{meta.text}</span>
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* 4. Safety & Direct-to-Canvas CTA */}
      <div className="bp-craft-sec bp-craft-safety">
        <div className="bp-craft-sec__title">
          <strong>4. 安全边界与直转蓝图画布</strong>
          <span className="bp-pill bp-pill--ok">AF-05/16 急停只读</span>
        </div>
        <div className="bp-chip-row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
          <div className="bp-chip-row">
            <button type="button" className={`bp-chip-btn${draft.safety.fault_reaction === "stop" ? " is-active" : ""}`} onClick={() => void savePatch({ safety: { ...draft.safety, fault_reaction: "stop" } })}>
              受控停机 (stop)
            </button>
            <button type="button" className={`bp-chip-btn${draft.safety.fault_reaction === "abort" ? " is-active" : ""}`} onClick={() => void savePatch({ safety: { ...draft.safety, fault_reaction: "abort" } })}>
              立即中止 (abort)
            </button>
            <button type="button" className={`bp-chip-btn${draft.safety.recovery_mode === "review_reset" ? " is-active" : ""}`} onClick={() => void savePatch({ safety: { ...draft.safety, recovery_mode: "review_reset" } })}>
              记断点+人工确认
            </button>
          </div>
          <button
            type="button"
            className="bp-primary"
            disabled={busy || saving || committing || totalSteps === 0}
            onClick={() => void handleCommitToCanvas()}
          >
            {committing ? "正在直转 AF 蓝图画布…" : "确定白板并直转蓝图画布 →"}
          </button>
        </div>
      </div>
    </section>
  );
}
