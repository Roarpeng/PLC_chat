import { useEffect, useMemo, useState } from "react";
import {
  fetchFlowTemplates,
  matchFlowTemplates,
  previewFlowTemplate,
  type BlueprintStation,
  type FlowTemplateMatch,
  type FlowTemplatePreview,
  type FlowTemplateSchema,
} from "../state/stationWorkspace";

export interface FlowTemplateModalProps {
  open: boolean;
  busy: boolean;
  stations: BlueprintStation[];
  initialTemplates?: FlowTemplateSchema[];
  initialNodeName?: string;
  onClose: () => void;
  onSubmit: (operation: Record<string, unknown>) => void;
}

export function quickLocalMatch(name: string, templates: FlowTemplateSchema[]): FlowTemplateMatch | null {
  const text = name.trim().toLowerCase();
  if (!text) return null;
  const pickTpl = templates.find((t) => t.id === "std.pick_pair");
  const placeTpl = templates.find((t) => t.id === "std.place_pair");
  let chosen: FlowTemplateSchema | undefined;
  const keywords: string[] = [];
  if (/(取|抓|吸)料|pick/i.test(text)) {
    chosen = pickTpl;
    keywords.push("取料");
  } else if (/(放|落|置)料|place/i.test(text)) {
    chosen = placeTpl;
    keywords.push("放料");
  }
  if (!chosen) return null;
  const inferred: Record<string, boolean | string> = { ...chosen.default_profile };
  if (/真空|吸盘/.test(text)) inferred.end_effector = "vacuum";
  if (/机器人|机械臂|机械手|robot/i.test(text)) inferred.controller = "robot_job";
  if (/无治具|纯停放/.test(text)) inferred.has_fixture = false;
  else if (/治具|夹紧|定位/.test(text)) inferred.has_fixture = true;
  if (/双传感|有无/.test(text)) inferred.part_sensor = "dual";
  if (/力控|扭矩|防顶撞/.test(text)) inferred.force_guard = true;
  return {
    template_id: chosen.id,
    template_name: chosen.name,
    short_badge: chosen.short_badge,
    version: chosen.version,
    confidence: 0.85,
    matched_keywords: keywords,
    suggested_mode: "pair",
    inferred_profile: inferred,
    reason: `已按命名自动适配：${chosen.name}`,
  };
}

export function FlowTemplateModal({
  open,
  busy,
  stations,
  initialTemplates,
  initialNodeName = "",
  onClose,
  onSubmit,
}: FlowTemplateModalProps) {
  const [templates, setTemplates] = useState<FlowTemplateSchema[]>(() => initialTemplates || []);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [nodeName, setNodeName] = useState(initialNodeName);
  const [selectedId, setSelectedId] = useState<string>(() => initialTemplates?.[0]?.id || "std.pick_pair");
  const [manualTemplate, setManualTemplate] = useState(false);
  const [manualProfile, setManualProfile] = useState(false);
  const [mode, setMode] = useState<"pair" | "attach_hand" | "station_only">("pair");
  const [handStation, setHandStation] = useState<string>("");
  const [profile, setProfile] = useState<Record<string, boolean | string>>(
    () => (initialTemplates?.[0]?.default_profile ? { ...initialTemplates[0].default_profile } : {}),
  );
  const [params, setParams] = useState<Record<string, number | boolean | string>>(
    () => (initialTemplates?.[0]?.default_params ? { ...initialTemplates[0].default_params } : {}),
  );
  const [matchResult, setMatchResult] = useState<FlowTemplateMatch | null>(null);
  const [preview, setPreview] = useState<FlowTemplatePreview | null>(null);

  const handCandidates = useMemo(
    () =>
      stations.filter(
        (st) =>
          (st.flow_nodes || []).some((fn) => fn.role === "hand") ||
          /执行器|机械手|机械臂|搬运/.test(st.name || ""),
      ),
    [stations],
  );

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setLoadError("");
    fetchFlowTemplates()
      .then((res) => {
        if (cancelled) return;
        const list = res.templates || [];
        setTemplates(list);
        if (list.length > 0) {
          const first = list[0];
          setSelectedId((prev) => (list.some((t) => t.id === prev) ? prev : first.id));
          const tpl = list.find((t) => t.id === selectedId) || first;
          setProfile((prev) => (Object.keys(prev).length ? prev : { ...tpl.default_profile }));
          setParams((prev) => (Object.keys(prev).length ? prev : { ...tpl.default_params }));
        }
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : "无法读取流程节点库");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    if (handCandidates.length > 0 && !handStation) {
      setHandStation(handCandidates[0].station);
    }
  }, [open, handCandidates, handStation]);

  const activeTemplate = useMemo(
    () => templates.find((t) => t.id === selectedId) || templates[0] || null,
    [templates, selectedId],
  );

  // Live name-based auto-match & capability inference
  useEffect(() => {
    if (!open) return;
    const trimmed = nodeName.trim();
    if (!trimmed) {
      setMatchResult(null);
      return;
    }
    const localHit = quickLocalMatch(trimmed, templates);
    if (localHit) {
      setMatchResult(localHit);
      if (!manualTemplate) setSelectedId(localHit.template_id);
      if (!manualProfile) setProfile((prev) => ({ ...prev, ...localHit.inferred_profile }));
    }
    const timer = window.setTimeout(() => {
      matchFlowTemplates(trimmed)
        .then((res) => {
          const hit = res.top_match || null;
          setMatchResult(hit);
          if (hit) {
            if (!manualTemplate) setSelectedId(hit.template_id);
            if (!manualProfile) {
              const targetTpl = templates.find((t) => t.id === hit.template_id);
              setProfile({ ...(targetTpl?.default_profile || {}), ...hit.inferred_profile });
            }
          }
        })
        .catch(() => {
          // Keep local match fallback quietly
        });
    }, 180);
    return () => window.clearTimeout(timer);
  }, [open, nodeName, templates, manualTemplate, manualProfile]);

  // Live preview of pruned steps & IO count
  useEffect(() => {
    if (!open || !activeTemplate) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      previewFlowTemplate({
        template_id: activeTemplate.id,
        name: nodeName.trim(),
        mode,
        profile,
        params,
      })
        .then((res) => {
          if (!cancelled) setPreview(res);
        })
        .catch(() => {
          // Non-blocking preview
        });
    }, 140);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, activeTemplate, nodeName, mode, profile, params]);

  if (!open) return null;

  function selectTemplate(tpl: FlowTemplateSchema) {
    setManualTemplate(true);
    setSelectedId(tpl.id);
    setProfile({ ...tpl.default_profile, ...(manualProfile ? profile : {}) });
    setParams({ ...tpl.default_params });
  }

  function handleSubmit() {
    if (!activeTemplate) return;
    onSubmit({
      kind: "instantiate_flow_node",
      template_id: activeTemplate.id,
      name: nodeName.trim() || (activeTemplate.id === "std.pick_pair" ? "取料工位" : "放料工位"),
      prompt: `从标准流程库植入「${nodeName.trim() || activeTemplate.name}」（${activeTemplate.short_badge}）`,
      mode,
      ...(mode === "attach_hand" && handStation ? { hand_station: handStation } : {}),
      profile,
      params,
    });
  }

  return (
    <div className="ft-modal-backdrop" role="presentation" onClick={onClose}>
      <section
        className="ft-modal"
        role="dialog"
        aria-modal="true"
        aria-label="从标准流程节点库创建节点"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="ft-modal__head">
          <div>
            <h2>标准流程节点库 · 一键植入</h2>
            <p className="bp-muted">
              选择或直接输入节点名称，系统自动适配对应标准流程模板并裁剪幽灵 IO，创建后仅需微调内部参数。
            </p>
          </div>
          <button type="button" className="ft-close-btn" aria-label="关闭流程库弹窗" onClick={onClose}>
            ×
          </button>
        </header>

        <div className="ft-name-bar">
          <label className="ft-name-bar__label" htmlFor="ft-node-name-input">
            节点命名（支持按名称自动适配模板与硬件能力）
          </label>
          <div className="ft-name-bar__row">
            <input
              id="ft-node-name-input"
              type="text"
              value={nodeName}
              placeholder="例如：真空上料取料位 / 带治具下料放料站 / 机器人取料位"
              onChange={(e) => {
                setNodeName(e.target.value);
                if (!e.target.value.trim()) {
                  setManualTemplate(false);
                  setManualProfile(false);
                }
              }}
            />
            {matchResult && (
              <div className="ft-match-banner" role="status">
                <span className="bp-badge bp-badge--call">{matchResult.short_badge}</span>
                <span>{matchResult.reason}</span>
              </div>
            )}
          </div>
        </div>

        {loadError && <div className="bp-error">{loadError}</div>}

        <div className="ft-grid">
          <aside className="ft-catalog" aria-label="可选标准流程模板">
            <div className="ft-section-title">流程模板目录 ({templates.length})</div>
            {loading && !templates.length && <p className="bp-muted">正在加载标准模板…</p>}
            {templates.map((tpl) => {
              const active = activeTemplate?.id === tpl.id;
              const matched = matchResult?.template_id === tpl.id;
              return (
                <button
                  key={tpl.id}
                  type="button"
                  className={`ft-tpl-card${active ? " is-active" : ""}`}
                  onClick={() => selectTemplate(tpl)}
                >
                  <div className="ft-tpl-card__top">
                    <span className="bp-badge">{tpl.short_badge}</span>
                    {matched && <span className="ft-auto-pill">已自动匹配</span>}
                  </div>
                  <strong>{tpl.name}</strong>
                  <small>{tpl.category}</small>
                  <p>{tpl.description}</p>
                </button>
              );
            })}
          </aside>

          <div className="ft-config">
            {activeTemplate ? (
              <>
                <div className="ft-section-title">1. 配对模式</div>
                <div className="ft-mode-row" role="radiogroup" aria-label="配对模式">
                  <label className={`ft-mode-opt${mode === "pair" ? " is-active" : ""}`}>
                    <input
                      type="radio"
                      name="ft-mode"
                      checked={mode === "pair"}
                      onChange={() => setMode("pair")}
                    />
                    <div>
                      <strong>新建执行器 + 工位成对</strong>
                      <small>自动生成 H2S/S2H 双侧步序与 7 路握手契约</small>
                    </div>
                  </label>
                  <label
                    className={`ft-mode-opt${mode === "attach_hand" ? " is-active" : ""}${
                      handCandidates.length === 0 ? " is-disabled" : ""
                    }`}
                  >
                    <input
                      type="radio"
                      name="ft-mode"
                      disabled={handCandidates.length === 0}
                      checked={mode === "attach_hand"}
                      onChange={() => setMode("attach_hand")}
                    />
                    <div>
                      <strong>接入已有执行器（1对N复用）</strong>
                      <small>
                        {handCandidates.length > 0
                          ? "在现有执行器下新增独立取/放子流程"
                          : "当前工程尚无执行器工站"}
                      </small>
                    </div>
                  </label>
                  <label className={`ft-mode-opt${mode === "station_only" ? " is-active" : ""}`}>
                    <input
                      type="radio"
                      name="ft-mode"
                      checked={mode === "station_only"}
                      onChange={() => setMode("station_only")}
                    />
                    <div>
                      <strong>仅建工位侧标准步序</strong>
                      <small>先生成 S2H 工位内部逻辑，后续再连线</small>
                    </div>
                  </label>
                </div>

                {mode === "attach_hand" && handCandidates.length > 0 && (
                  <div className="ft-inline-field">
                    <label htmlFor="ft-hand-select">选择目标执行器工站</label>
                    <select
                      id="ft-hand-select"
                      value={handStation}
                      onChange={(e) => setHandStation(e.target.value)}
                    >
                      {handCandidates.map((st) => (
                        <option key={st.station} value={st.station}>
                          {st.station} · {st.name}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div className="ft-section-title">2. 硬件能力裁剪（消灭幽灵 IO）</div>
                <div className="ft-cap-grid">
                  {activeTemplate.capabilities.map((cap) => {
                    const val = profile[cap.key] ?? cap.default;
                    return (
                      <div key={cap.key} className="ft-cap-item">
                        <div className="ft-cap-item__head">
                          <label htmlFor={`ft-cap-${cap.key}`}>{cap.label}</label>
                          {cap.kind === "bool" ? (
                            <input
                              id={`ft-cap-${cap.key}`}
                              type="checkbox"
                              checked={Boolean(val)}
                              onChange={(e) => {
                                setManualProfile(true);
                                setProfile((prev) => ({ ...prev, [cap.key]: e.target.checked }));
                              }}
                            />
                          ) : (
                            <select
                              id={`ft-cap-${cap.key}`}
                              value={String(val)}
                              onChange={(e) => {
                                setManualProfile(true);
                                setProfile((prev) => ({ ...prev, [cap.key]: e.target.value }));
                              }}
                            >
                              {cap.options.map((opt) => (
                                <option key={opt.value} value={opt.value}>
                                  {opt.label}
                                </option>
                              ))}
                            </select>
                          )}
                        </div>
                        {cap.hint && <small className="bp-muted">{cap.hint}</small>}
                      </div>
                    );
                  })}
                </div>

                <div className="ft-section-title">3. 将植入的步序与 IO 预览</div>
                {preview ? (
                  <div className="ft-preview-box">
                    <div className="ft-preview-stats">
                      <span className="bp-badge">工位信号 {preview.station_io_count} 点</span>
                      {mode !== "station_only" && (
                        <>
                          <span className="bp-badge">执行器信号 {preview.hand_io_count} 点</span>
                          <span className="bp-badge bp-badge--call">
                            自动握手契约 {preview.handshake_ports} 路
                          </span>
                        </>
                      )}
                    </div>
                    <div className="ft-step-strip">
                      {preview.steps.map((s) => (
                        <div key={s.step} className="ft-step-chip">
                          <span className="ft-step-chip__no">Step {String(s.step).padStart(2, "0")}</span>
                          <strong>{s.name.replace(/^\d+\s*/, "")}</strong>
                          <span className={s.locked ? "ft-lock-tag is-locked" : "ft-lock-tag"}>
                            {s.locked ? "🔒 安全骨架" : "🔧 可微调"}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : (
                  <p className="bp-muted">正在计算裁剪后步序…</p>
                )}
              </>
            ) : (
              <p className="bp-muted">请选择一个标准流程模板</p>
            )}
          </div>
        </div>

        <footer className="ft-modal__foot">
          <button type="button" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button
            type="button"
            className="bp-primary"
            disabled={busy || !activeTemplate}
            onClick={handleSubmit}
          >
            {busy ? "正在生成…" : "植入流程并生成提案"}
          </button>
        </footer>
      </section>
    </div>
  );
}
