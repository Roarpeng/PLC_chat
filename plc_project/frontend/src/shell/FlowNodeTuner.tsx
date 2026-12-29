import { useEffect, useMemo, useState } from "react";
import {
  fetchFlowTemplates,
  saveStationAsTemplate,
  type BlueprintStation,
  type FlowNodeInstance,
  type FlowTemplateSchema,
} from "../state/stationWorkspace";

export interface FlowNodeTunerProps {
  projectId?: string;
  station: BlueprintStation;
  initialNodeId?: string;
  busy: boolean;
  draftPending: boolean;
  onTune: (operation: Record<string, unknown>) => void;
  onDetach: (stationId: string, nodeId: string) => void;
  onSavedTemplate?: (templateName: string) => void;
  onSwitchRawEditor?: () => void;
}

export function FlowNodeTuner({
  projectId,
  station,
  initialNodeId,
  busy,
  draftPending,
  onTune,
  onDetach,
  onSavedTemplate,
  onSwitchRawEditor,
}: FlowNodeTunerProps) {
  const nodes = station.flow_nodes || [];
  const [selectedNodeId, setSelectedNodeId] = useState<string>(
    () => initialNodeId || nodes[0]?.id || "",
  );
  const [schemas, setSchemas] = useState<FlowTemplateSchema[]>([]);
  const [confirmDetach, setConfirmDetach] = useState(false);
  const [saveOpen, setSaveOpen] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [saveBadge, setSaveBadge] = useState("CUSTOM v1");
  const [saveKeywords, setSaveKeywords] = useState("");
  const [saveBusy, setSaveBusy] = useState(false);
  const [saveError, setSaveError] = useState("");

  useEffect(() => {
    if (initialNodeId && nodes.some((n) => n.id === initialNodeId)) {
      setSelectedNodeId(initialNodeId);
    } else if (!nodes.some((n) => n.id === selectedNodeId)) {
      setSelectedNodeId(nodes[0]?.id || "");
    }
    setConfirmDetach(false);
  }, [initialNodeId, nodes, selectedNodeId]);

  useEffect(() => {
    fetchFlowTemplates({ includeSubflows: true })
      .then((res) => setSchemas(res.templates || []))
      .catch(() => {
        // Fallback smoothly to instance keys
      });
  }, []);

  const activeNode: FlowNodeInstance | undefined = useMemo(
    () => nodes.find((n) => n.id === selectedNodeId) || nodes[0],
    [nodes, selectedNodeId],
  );

  const activeSchema = useMemo(
    () => schemas.find((s) => s.id === activeNode?.template) || null,
    [schemas, activeNode],
  );

  const [profile, setProfile] = useState<Record<string, boolean | string>>({});
  const [params, setParams] = useState<Record<string, number | boolean | string>>({});
  const [hooks, setHooks] = useState<Record<string, Record<string, unknown>>>({});

  useEffect(() => {
    if (!activeNode) return;
    setProfile({ ...(activeNode.profile || {}) } as Record<string, boolean | string>);
    setParams({ ...(activeNode.params || {}) });
    setHooks(JSON.parse(JSON.stringify(activeNode.hooks || {})));
    setConfirmDetach(false);
  }, [activeNode]);

  const hasUnsavedTunerChanges = useMemo(() => {
    if (!activeNode || activeNode.detached) return false;
    return (
      JSON.stringify(profile) !== JSON.stringify(activeNode.profile || {}) ||
      JSON.stringify(params) !== JSON.stringify(activeNode.params || {}) ||
      JSON.stringify(hooks) !== JSON.stringify(activeNode.hooks || {})
    );
  }, [activeNode, profile, params, hooks]);

  const isPick = activeNode?.template.includes("pick") ?? false;
  const isWork = activeNode?.template.includes("general_work") ?? false;
  const shortBadge = activeNode
    ? activeSchema?.short_badge ||
      (isWork ? `STD-WORK v${activeNode.version}` : isPick ? `STD-PICK v${activeNode.version}` : `STD-PLACE v${activeNode.version}`)
    : "CUSTOM v1";

  async function handleSaveAsTemplate() {
    if (!projectId) return;
    setSaveBusy(true);
    setSaveError("");
    try {
      if (activeNode && !activeNode.detached && hasUnsavedTunerChanges) {
        await Promise.resolve(
          onTune({
            kind: "tune_flow_node",
            station: station.station,
            node_id: activeNode.id,
            profile,
            params,
            hooks,
            prompt: `微调 ${station.station} 流程节点「${activeNode.label || shortBadge}」参数与工艺槽`,
          }),
        );
      }
      const tunerOverrides =
        activeNode && !activeNode.detached
          ? {
              profile,
              params,
              hooks,
              default_profile: profile,
              default_params: params,
              default_hooks: hooks,
            }
          : {};
      const res = await saveStationAsTemplate(projectId, station.station, {
        name: saveName.trim() || `${station.name || station.station}模板`,
        short_badge: saveBadge.trim() || "CUSTOM v1",
        keywords: saveKeywords,
        ...tunerOverrides,
      });
      setSaveOpen(false);
      setSaveName("");
      setSaveKeywords("");
      onSavedTemplate?.(res.template.name);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "保存自定义模板失败");
    } finally {
      setSaveBusy(false);
    }
  }

  const saveTemplateSection = projectId ? (
    <>
      <div className="ft-tuner__actions" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginTop: 8 }}>
        <button
          type="button"
          className="bp-chip-btn"
          disabled={busy || saveBusy}
          onClick={() => {
            if (!saveName) setSaveName(`${station.name || station.station}标准模板`);
            setSaveOpen((v) => !v);
          }}
        >
          {saveOpen ? "收起存模板" : "存为自定义模板"}
        </button>
      </div>
      {saveOpen && (
        <div className="bp-mini-card" style={{ padding: 10, display: "grid", gap: 6, marginTop: 8 }}>
          <strong style={{ fontSize: 12 }}>将当前工站参数保存为可复用模板</strong>
          {hasUnsavedTunerChanges && (
            <small className="bp-muted">检测到未提交的参数微调，保存模板时将自动同步当前参数与工艺槽设置。</small>
          )}
          {saveError && <div className="bp-error">{saveError}</div>}
          <input
            type="text"
            aria-label="新模板名称"
            placeholder="模板名称"
            value={saveName}
            onChange={(e) => setSaveName(e.target.value)}
          />
          <div className="bp-inline-row" style={{ gap: 6 }}>
            <input
              type="text"
              aria-label="模板徽标"
              placeholder="徽标（如 CUSTOM v1）"
              value={saveBadge}
              onChange={(e) => setSaveBadge(e.target.value)}
              style={{ maxWidth: 110 }}
            />
            <input
              type="text"
              aria-label="触发关键词"
              placeholder="自动匹配关键词（逗号分隔）"
              value={saveKeywords}
              onChange={(e) => setSaveKeywords(e.target.value)}
            />
          </div>
          <div className="bp-inline-row" style={{ justifyContent: "flex-end", gap: 6 }}>
            <button type="button" onClick={() => setSaveOpen(false)} disabled={saveBusy}>
              取消
            </button>
            <button
              type="button"
              className="bp-primary"
              disabled={saveBusy}
              onClick={() => void handleSaveAsTemplate()}
            >
              {saveBusy ? "保存中…" : "确认保存"}
            </button>
          </div>
        </div>
      )}
    </>
  ) : null;

  if (!activeNode) {
    return (
      <div className="ft-tuner" aria-label="标准流程节点微调面板">
        <p className="bp-muted">当前工站暂无标准流程模板节点，仍可直接将当前工站保存为自定义模板。</p>
        {saveTemplateSection}
      </div>
    );
  }
  const paramDefs = activeSchema?.params || Object.keys(params).map((k) => ({
    key: k,
    label: k,
    type: "int" as const,
    default: params[k],
    unit: "ms",
    min: 0,
    max: 60000,
    step: 50,
  }));
  const capDefs = activeSchema?.capabilities || [];
  const hookDefs = activeSchema?.hooks || [];

  function handleTuneSubmit() {
    if (!activeNode) return;
    onTune({
      kind: "tune_flow_node",
      station: station.station,
      node_id: activeNode.id,
      profile,
      params,
      hooks,
      prompt: `微调 ${station.station} 流程节点「${activeNode.label || shortBadge}」参数与工艺槽`,
    });
  }

  return (
    <div className="ft-tuner" aria-label="标准流程节点微调面板">
      {nodes.length > 1 && (
        <div className="ft-tuner__selector" style={{ flexDirection: "column", alignItems: "stretch", gap: 6 }}>
          <div className="bp-chip-row" role="tablist" aria-label="工站内置流程切换">
            {nodes.map((node) => {
              const tabLabel = node.template.includes("pick")
                ? "取料流程"
                : node.template.includes("place")
                  ? "放料流程"
                  : node.label || node.template;
              return (
                <button
                  key={node.id}
                  type="button"
                  role="tab"
                  aria-selected={activeNode.id === node.id}
                  className={activeNode.id === node.id ? "bp-chip-btn is-active" : "bp-chip-btn"}
                  onClick={() => setSelectedNodeId(node.id)}
                >
                  {tabLabel}（步 {node.step_range[0]}–{node.step_range[1]}）
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="ft-tuner__header">
        <div className="ft-tuner__badges">
          <span className="bp-badge bp-badge--call">{shortBadge}</span>
          {activeNode.peer_station && (
            <span className="bp-badge">对接：{activeNode.peer_station}</span>
          )}
          <span className={`ft-lock-tag${activeNode.detached ? " is-detached" : " is-locked"}`}>
            {activeNode.detached ? "已拆解（自由编辑）" : "🔒 安全骨架保护"}
          </span>
        </div>
        <strong>{activeNode.label || activeNode.id}</strong>
      </div>

      {draftPending && (
        <div className="bp-sub-notice">
          当前已有未应用草案；以下微调将基于已应用版本生成新草案。
        </div>
      )}

      {activeNode.detached ? (
        <div className="ft-detached-box">
          <p>
            该节点已执行「拆解为普通步骤」，模板安全锁已解除，不能再通过模板整体覆盖；请在单步编辑中自由修改，或直接沉淀为新的自定义模板。
          </p>
          {onSwitchRawEditor && (
            <button type="button" className="bp-primary" onClick={onSwitchRawEditor}>
              前往单步编辑
            </button>
          )}
          {saveTemplateSection}
        </div>
      ) : (
        <>
          <div className="ft-tuner__section">
            <div className="ft-section-title">L1 参数微调（超时 · 稳定延时 · 重试）</div>
            <div className="ft-param-list">
              {paramDefs.map((fld) => (
                <label key={fld.key} className="ft-param-row">
                  <span>
                    {fld.label}
                    {fld.hint ? <small className="bp-muted"> · {fld.hint}</small> : null}
                  </span>
                  <div className="ft-param-row__input">
                    <input
                      type="number"
                      aria-label={fld.label}
                      min={fld.min ?? undefined}
                      max={fld.max ?? undefined}
                      step={fld.step ?? 10}
                      value={Number(params[fld.key] ?? fld.default ?? 0)}
                      disabled={busy}
                      onChange={(e) =>
                        setParams((prev) => ({ ...prev, [fld.key]: Number(e.target.value) }))
                      }
                    />
                    {fld.unit && <span className="ft-unit">{fld.unit}</span>}
                  </div>
                </label>
              ))}
            </div>
          </div>

          {hookDefs.length > 0 && (
            <div className="ft-tuner__section">
              <div className="ft-section-title">L2 工艺插槽微调（Hook Slots）</div>
              {hookDefs.map((slot) => {
                const slotVal = hooks[slot.key] || {};
                return (
                  <div key={slot.key} className="ft-hook-card">
                    <div className="ft-hook-card__title">
                      <strong>{slot.label}</strong>
                      <small className="bp-muted">{slot.description}</small>
                    </div>
                    {slot.fields.map((field) => {
                      const val = String(slotVal[field.key] ?? "");
                      return (
                        <label key={field.key} className="ft-hook-field">
                          <span>{field.label}</span>
                          {field.type === "select" ? (
                            <select
                              value={val || (field.options?.[0] ?? "abort")}
                              disabled={busy}
                              onChange={(e) =>
                                setHooks((prev) => ({
                                  ...prev,
                                  [slot.key]: { ...(prev[slot.key] || {}), [field.key]: e.target.value },
                                }))
                              }
                            >
                              {(field.options || []).map((opt) => (
                                <option key={opt} value={opt}>
                                  {opt === "abort" ? "abort · 全单元中止" : opt === "stop" ? "stop · 受控停止" : "hold · 原位保持"}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              type="text"
                              value={val}
                              placeholder={field.placeholder || ""}
                              disabled={busy}
                              onChange={(e) =>
                                setHooks((prev) => ({
                                  ...prev,
                                  [slot.key]: { ...(prev[slot.key] || {}), [field.key]: e.target.value },
                                }))
                              }
                            />
                          )}
                        </label>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          )}

          {capDefs.length > 0 && (
            <div className="ft-tuner__section">
              <div className="ft-section-title">L1 硬件能力同步裁剪</div>
              <div className="ft-cap-grid is-compact">
                {capDefs.map((cap) => {
                  const val = profile[cap.key] ?? cap.default;
                  return (
                    <div key={cap.key} className="ft-cap-item">
                      <div className="ft-cap-item__head">
                        <label htmlFor={`ft-tune-cap-${cap.key}`}>{cap.label}</label>
                        {cap.kind === "bool" ? (
                          <input
                            id={`ft-tune-cap-${cap.key}`}
                            type="checkbox"
                            checked={Boolean(val)}
                            disabled={busy}
                            onChange={(e) =>
                              setProfile((prev) => ({ ...prev, [cap.key]: e.target.checked }))
                            }
                          />
                        ) : (
                          <select
                            id={`ft-tune-cap-${cap.key}`}
                            value={String(val)}
                            disabled={busy}
                            onChange={(e) =>
                              setProfile((prev) => ({ ...prev, [cap.key]: e.target.value }))
                            }
                          >
                            {cap.options.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          <div className="ft-tuner__actions" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <button type="button" className="bp-primary" disabled={busy} onClick={handleTuneSubmit}>
              {busy ? "正在生成…" : "生成微调提案"}
            </button>
          </div>

          {saveTemplateSection}

          <div className="ft-tuner__escape">
            {!confirmDetach ? (
              <button
                type="button"
                className="ft-detach-btn"
                disabled={busy}
                onClick={() => setConfirmDetach(true)}
              >
                L3 逃生舱：拆解为普通步骤
              </button>
            ) : (
              <div className="ft-detach-confirm">
                <span>拆解后将解除安全骨架锁定并支持自由增删单步，确认？</span>
                <div className="bp-chip-row">
                  <button
                    type="button"
                    className="bp-danger"
                    disabled={busy}
                    onClick={() => onDetach(station.station, activeNode.id)}
                  >
                    确认拆解
                  </button>
                  <button type="button" disabled={busy} onClick={() => setConfirmDetach(false)}>
                    取消
                  </button>
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
