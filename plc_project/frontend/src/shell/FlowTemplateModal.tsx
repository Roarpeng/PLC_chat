import { useEffect, useMemo, useState } from "react";
import {
  createCustomFlowTemplate,
  deleteCustomFlowTemplate,
  fetchFlowTemplates,
  matchFlowTemplates,
  previewFlowTemplate,
  updateCustomFlowTemplate,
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
  initialMode?: "attach_existing" | "pair" | "attach_hand" | "station_only";
  initialTargetStation?: string;
  initialHandStation?: string;
  onClose: () => void;
  onSubmit: (operation: Record<string, unknown>) => void;
}

const PICK_PLACE_NAME_RE =
  /(?:取放|取料|放料|上料|下料|移栽|搬运|抓取|落料|休息工?位|工具休息|工具位|工具座|换爪|刀库|pick|place|dock|load|unload)/i;
const TOOL_REST_NAME_RE =
  /(?:工具休息工?位|工具取放工?位|休息工?位|工具休息|休息位|工具座|刀库|tool_rest|tool_dock|纯工位|不带运动|互斥取放)/i;
const ROBOT_PAIR_CUE_RE = /(?:机器人|机械臂|机器臂|机械手|kuka|abb|fanuc|robot|真空|吸盘|夹爪|伺服)/i;
const GENERAL_WORK_NAME_RE =
  /(?:加工|拧紧|焊接|检测|拍照|视觉|装配|压装|点胶|测试|贴标|打标|打磨|work|inspect|test|weld|press|assemble)/i;

function isToolRestTemplate(tpl?: FlowTemplateSchema | null): boolean {
  if (!tpl) return false;
  return tpl.id === "std.tool_rest_station" || tpl.base_template_id === "std.tool_rest_station";
}

function isWorkTemplate(tpl?: FlowTemplateSchema | null): boolean {
  if (!tpl) return false;
  return tpl.id === "std.general_work_station" || tpl.base_template_id === "std.general_work_station";
}

function isStationOnlyTemplate(tpl?: FlowTemplateSchema | null): boolean {
  if (!tpl) return false;
  if (Array.isArray(tpl.roles) && tpl.roles.length > 0 && !tpl.roles.includes("pair")) {
    return true;
  }
  return isWorkTemplate(tpl) || isToolRestTemplate(tpl);
}

export function quickLocalMatch(name: string, templates: FlowTemplateSchema[]): FlowTemplateMatch | null {
  const text = name.trim().toLowerCase();
  if (!text) return null;

  let chosen: FlowTemplateSchema | undefined;
  const keywords: string[] = [];

  for (const tpl of templates) {
    if (!tpl.is_custom) continue;
    const hitKw = (tpl.keywords || []).find((k) => k && text.includes(k.toLowerCase()));
    if (hitKw) {
      chosen = tpl;
      keywords.push(hitKw);
      break;
    }
  }

  if (!chosen && TOOL_REST_NAME_RE.test(text) && !ROBOT_PAIR_CUE_RE.test(text)) {
    chosen = templates.find((t) => t.id === "std.tool_rest_station");
    if (chosen) keywords.push("纯工位取放/工具休息工位");
  }
  if (!chosen && PICK_PLACE_NAME_RE.test(text)) {
    chosen = templates.find((t) => t.id === "std.pick_place_station");
    if (chosen) keywords.push("标准取放工位");
  }
  if (!chosen && GENERAL_WORK_NAME_RE.test(text)) {
    chosen = templates.find((t) => t.id === "std.general_work_station");
    if (chosen) keywords.push("通用作业工位");
  }
  if (!chosen) return null;

  const inferred: Record<string, boolean | string> = { ...chosen.default_profile };
  if (isToolRestTemplate(chosen)) {
    if (/无盖|无保护|无锁紧|纯光电|无气缸/.test(text)) inferred.has_dock = false;
    if (/双传感|有无/.test(text)) inferred.part_sensor = "dual";
    if (/无toolid|无工具id|无识别|不识别/i.test(text)) inferred.has_tool_id = false;
    if (/专属|专用|固定工具|绑定工具/.test(text)) inferred.exclusive_slot = true;
  } else if (isWorkTemplate(chosen)) {
    if (/无夹具|无气缸|纯检测/.test(text)) inferred.has_fixture = false;
    if (/无传感|无到位/.test(text)) inferred.has_part_sensor = false;
    if (/检测|拍照|视觉|测试|合格|ok/i.test(text)) inferred.has_result_ok = true;
    if (/松开|释放/.test(text)) inferred.fault_fixture_policy = "release";
  } else {
    if (/真空|吸盘/.test(text)) inferred.end_effector = "vacuum";
    if (/机器人|机械臂|机器臂|机械手|kuka|abb|fanuc|robot/i.test(text)) inferred.controller = "robot_job";
    if (/无治具|纯停放/.test(text)) inferred.has_fixture = false;
    else if (/旋转气缸|保护气缸|保护|治具|夹紧|定位/.test(text)) inferred.has_fixture = true;
    if (/双传感|有无/.test(text)) inferred.part_sensor = "dual";
    if (/力控|扭矩|防顶撞/.test(text)) inferred.force_guard = true;
  }

  return {
    template_id: chosen.id,
    template_name: chosen.name,
    short_badge: chosen.short_badge,
    version: chosen.version,
    confidence: chosen.is_custom ? 0.94 : 0.88,
    matched_keywords: keywords,
    suggested_mode: isStationOnlyTemplate(chosen) ? "station_only" : "pair",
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
  initialMode,
  initialTargetStation = "",
  initialHandStation = "",
  onClose,
  onSubmit,
}: FlowTemplateModalProps) {
  const [templates, setTemplates] = useState<FlowTemplateSchema[]>(() => initialTemplates || []);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [nodeName, setNodeName] = useState(initialNodeName);
  const [selectedId, setSelectedId] = useState<string>(
    () => initialTemplates?.[0]?.id || "std.pick_place_station",
  );
  const [manualTemplate, setManualTemplate] = useState(false);
  const [manualProfile, setManualProfile] = useState(false);
  const [mode, setMode] = useState<"attach_existing" | "pair" | "attach_hand" | "station_only">(
    () => initialMode || "pair",
  );
  const [targetStation, setTargetStation] = useState<string>(() => initialTargetStation);
  const [handStation, setHandStation] = useState<string>(() => initialHandStation);
  const [instanceCount, setInstanceCount] = useState<number>(1);
  const [wireToScheduler, setWireToScheduler] = useState<boolean>(false);
  const [profile, setProfile] = useState<Record<string, boolean | string>>(
    () => (initialTemplates?.[0]?.default_profile ? { ...initialTemplates[0].default_profile } : {}),
  );
  const [params, setParams] = useState<Record<string, number | boolean | string>>(
    () => (initialTemplates?.[0]?.default_params ? { ...initialTemplates[0].default_params } : {}),
  );
  const [matchResult, setMatchResult] = useState<FlowTemplateMatch | null>(null);
  const [preview, setPreview] = useState<FlowTemplatePreview | null>(null);

  // Custom template management state
  const [customFormOpen, setCustomFormOpen] = useState(false);
  const [editingCustomId, setEditingCustomId] = useState<string | null>(null);
  const [customName, setCustomName] = useState("");
  const [customBadge, setCustomBadge] = useState("CUSTOM v1");
  const [customBaseId, setCustomBaseId] = useState<
    "std.tool_rest_station" | "std.pick_place_station" | "std.general_work_station"
  >("std.pick_place_station");
  const [customKeywords, setCustomKeywords] = useState("");
  const [customDesc, setCustomDesc] = useState("");
  const [customSaving, setCustomSaving] = useState(false);
  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);

  const physicalStations = useMemo(
    () => stations.filter((st) => st.role !== "process"),
    [stations],
  );
  const hasScheduler = useMemo(
    () => stations.some((st) => st.role === "process"),
    [stations],
  );

  const handCandidates = useMemo(
    () =>
      physicalStations.filter(
        (st) =>
          (st.flow_nodes || []).some((fn) => fn.role === "hand") ||
          Object.values(st.devices || {}).some((dev) => dev.driver === "robot_job") ||
          /执行器|机器人|机械臂|机器臂|机械手|搬运/.test(st.name || ""),
      ),
    [physicalStations],
  );

  function refreshCatalog(preferId?: string) {
    setLoading(true);
    setLoadError("");
    return fetchFlowTemplates()
      .then((res) => {
        const list = res.templates || [];
        setTemplates(list);
        if (list.length > 0) {
          const prevStillExists = list.some((t) => t.id === selectedId);
          const targetId =
            preferId && list.some((t) => t.id === preferId)
              ? preferId
              : prevStillExists
                ? selectedId
                : list[0].id;
          setSelectedId(targetId);
          const tpl = list.find((t) => t.id === targetId) || list[0];
          const shouldReset = Boolean(preferId) || !prevStillExists;
          setProfile((prev) => (Object.keys(prev).length && !shouldReset ? prev : { ...tpl.default_profile }));
          setParams((prev) => (Object.keys(prev).length && !shouldReset ? prev : { ...tpl.default_params }));
        }
      })
      .catch((err) => {
        setLoadError(err instanceof Error ? err.message : "无法读取标准工位模板库");
      })
      .finally(() => setLoading(false));
  }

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
        if (!cancelled) setLoadError(err instanceof Error ? err.message : "无法读取标准工位模板库");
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
    setNodeName(initialNodeName || "");
    setManualTemplate(false);
    setManualProfile(false);
    setInstanceCount(1);
    setWireToScheduler(false);
    setCustomFormOpen(false);
    setEditingCustomId(null);
    setDeleteConfirmId(null);
    if (initialMode) {
      setMode(initialMode);
    } else if (initialTargetStation) {
      setMode("attach_existing");
    } else {
      setMode("pair");
    }
    const nonHand =
      physicalStations.find((st) => !handCandidates.some((h) => h.station === st.station)) || physicalStations[0];
    setTargetStation(initialTargetStation || nonHand?.station || "");
    setHandStation(initialHandStation || handCandidates[0]?.station || "");
  }, [open, initialNodeName, initialMode, initialTargetStation, initialHandStation, physicalStations, handCandidates]);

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
  const activeIsWork = isStationOnlyTemplate(activeTemplate);
  const activeIsToolRest = isToolRestTemplate(activeTemplate);

  // Keep mode valid when switching between Pick+Place and General Work templates
  useEffect(() => {
    if (!open || !activeTemplate) return;
    if (activeIsWork && (mode === "pair" || mode === "attach_hand")) {
      setMode("station_only");
    } else if (!activeIsWork && mode === "station_only" && !initialMode) {
      setMode("pair");
    }
  }, [open, activeTemplate, activeIsWork]);

  // Live name-based auto-match & capability inference
  useEffect(() => {
    if (!open) return;
    const trimmed = nodeName.trim();
    if (!trimmed) {
      setMatchResult(null);
      return;
    }
    let cancelled = false;
    const localHit = quickLocalMatch(trimmed, templates);
    if (localHit) {
      setMatchResult(localHit);
      if (!manualTemplate) setSelectedId(localHit.template_id);
      if (!manualProfile) setProfile((prev) => ({ ...prev, ...localHit.inferred_profile }));
    }
    const timer = window.setTimeout(() => {
      matchFlowTemplates(trimmed)
        .then((res) => {
          if (cancelled) return;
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
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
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
    setProfile({ ...tpl.default_profile });
    setParams({ ...tpl.default_params });
    if (isStationOnlyTemplate(tpl)) {
      if (mode === "pair" || mode === "attach_hand") setMode("station_only");
    } else if (mode === "station_only") {
      setMode("pair");
    }
  }

  function openNewCustomForm() {
    setEditingCustomId(null);
    setCustomName("");
    setCustomBadge("CUSTOM v1");
    setCustomBaseId(
      activeIsToolRest
        ? "std.tool_rest_station"
        : isWorkTemplate(activeTemplate)
          ? "std.general_work_station"
          : "std.pick_place_station",
    );
    setCustomKeywords("");
    setCustomDesc("");
    setCustomFormOpen(true);
  }

  function openEditCustomForm(tpl: FlowTemplateSchema) {
    setEditingCustomId(tpl.id);
    setCustomName(tpl.name);
    setCustomBadge(tpl.short_badge);
    setCustomBaseId(
      tpl.base_template_id === "std.tool_rest_station"
        ? "std.tool_rest_station"
        : tpl.base_template_id === "std.general_work_station"
          ? "std.general_work_station"
          : "std.pick_place_station",
    );
    setCustomKeywords((tpl.keywords || []).join(", "));
    setCustomDesc(tpl.description || "");
    setCustomFormOpen(true);
  }

  async function handleSaveCustomTemplate() {
    if (!customName.trim()) {
      setLoadError("请填写自定义模板名称");
      return;
    }
    setCustomSaving(true);
    setLoadError("");
    const payload = {
      name: customName.trim(),
      short_badge: customBadge.trim() || "CUSTOM v1",
      base_template_id: customBaseId,
      keywords: customKeywords,
      description: customDesc.trim(),
      default_profile: profile,
      default_params: params,
    };
    try {
      const saved = editingCustomId
        ? await updateCustomFlowTemplate(editingCustomId, payload)
        : await createCustomFlowTemplate(payload);
      setCustomFormOpen(false);
      setEditingCustomId(null);
      await refreshCatalog(saved.template.id);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "保存自定义模板失败");
    } finally {
      setCustomSaving(false);
    }
  }

  async function handleDeleteCustomTemplate(id: string) {
    setCustomSaving(true);
    setLoadError("");
    try {
      await deleteCustomFlowTemplate(id);
      setDeleteConfirmId(null);
      await refreshCatalog();
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "删除自定义模板失败");
    } finally {
      setCustomSaving(false);
    }
  }

  function handleSubmit() {
    if (!activeTemplate) return;
    const resolvedName =
      nodeName.trim() || (activeIsToolRest ? "工具休息工位" : activeIsWork ? "通用作业工位" : "标准取放工位");
    const effectiveProfile = { ...profile };
    const handIsRobot = handCandidates.some(
      (h) =>
        h.station === handStation &&
        Object.values(h.devices || {}).some((d) => d.driver === "robot_job"),
    );
    if (mode === "attach_existing" && !activeIsWork && handIsRobot) {
      effectiveProfile.controller = "robot_job";
    }
    const clampedCount = Math.max(1, Math.min(8, instanceCount));
    onSubmit({
      kind: "instantiate_flow_node",
      template_id: activeTemplate.id,
      name: resolvedName,
      prompt: `从标准工位模板库植入「${resolvedName}」（${activeTemplate.short_badge}）`,
      mode,
      ...(mode === "attach_existing" && targetStation ? { station: targetStation } : {}),
      ...(!activeIsWork && mode === "attach_existing"
        ? { hand_station: handStation || "none" }
        : !activeIsWork && mode === "attach_hand" && handStation
          ? { hand_station: handStation }
          : {}),
      ...(mode !== "attach_existing" && clampedCount > 1 ? { instance_count: clampedCount } : {}),
      ...(mode !== "attach_existing" && wireToScheduler ? { wire_to_scheduler: true } : {}),
      profile: effectiveProfile,
      params,
    });
  }

  return (
    <div className="ft-modal-backdrop" role="presentation" onClick={onClose}>
      <section
        className="ft-modal"
        role="dialog"
        aria-modal="true"
        aria-label="新建与植入标准工位节点"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="ft-modal__head">
          <div>
            <h2>新建 / 植入标准工位节点</h2>
            <p className="bp-muted">
              按物理工位类型选择模板：取放工位默认成套包含「取料 + 放料」双流程，支持多实例复制与自定义模板沉淀。
            </p>
          </div>
          <button type="button" className="ft-close-btn" aria-label="关闭工位模板库弹窗" onClick={onClose}>
            ×
          </button>
        </header>

        <div className="ft-name-bar">
          <label className="ft-name-bar__label" htmlFor="ft-node-name-input">
            工位命名（输入即自动适配标准模板与硬件能力）
          </label>
          <div className="ft-name-bar__row">
            <input
              id="ft-node-name-input"
              type="text"
              value={nodeName}
              placeholder="例如：工具休息工位 / 真空上料取放站 / 视觉检测工位 / 拧紧装配工位"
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
          <aside className="ft-catalog" aria-label="标准工位模板目录">
            <div className="bp-split-line" style={{ marginBottom: 4 }}>
              <div className="ft-section-title" style={{ marginBottom: 0 }}>
                工位模板 ({templates.length})
              </div>
              <button
                type="button"
                className="bp-chip-btn"
                style={{ fontSize: 11, padding: "2px 8px" }}
                onClick={() => (customFormOpen ? setCustomFormOpen(false) : openNewCustomForm())}
              >
                {customFormOpen ? "收起表单" : "+ 新增自定义模板"}
              </button>
            </div>

            {customFormOpen && (
              <div className="bp-mini-card" style={{ padding: 10, display: "grid", gap: 6, marginBottom: 6 }}>
                <strong style={{ fontSize: 12 }}>{editingCustomId ? "编辑自定义模板" : "新建自定义工位模板"}</strong>
                <input
                  type="text"
                  aria-label="自定义模板名称"
                  placeholder="模板名称（如：KUKA换爪休息工位）"
                  value={customName}
                  onChange={(e) => setCustomName(e.target.value)}
                />
                <div className="bp-inline-row" style={{ gap: 6 }}>
                  <input
                    type="text"
                    aria-label="短徽标"
                    placeholder="徽标（如 KUKA-DOCK）"
                    value={customBadge}
                    onChange={(e) => setCustomBadge(e.target.value)}
                    style={{ maxWidth: 110 }}
                  />
                  <select
                    aria-label="底层基础模板"
                    value={customBaseId}
                    onChange={(e) =>
                      setCustomBaseId(
                        e.target.value as
                          | "std.tool_rest_station"
                          | "std.pick_place_station"
                          | "std.general_work_station",
                      )
                    }
                  >
                    <option value="std.tool_rest_station">基于：纯取放 / 工具休息工位</option>
                    <option value="std.pick_place_station">基于：标准取放双流程</option>
                    <option value="std.general_work_station">基于：通用作业工位</option>
                  </select>
                </div>
                <input
                  type="text"
                  aria-label="自动匹配关键词"
                  placeholder="触发关键词（逗号分隔，如：换爪,休息位）"
                  value={customKeywords}
                  onChange={(e) => setCustomKeywords(e.target.value)}
                />
                <input
                  type="text"
                  aria-label="模板说明"
                  placeholder="适用场景说明（可选）"
                  value={customDesc}
                  onChange={(e) => setCustomDesc(e.target.value)}
                />
                <div className="bp-inline-row" style={{ justifyContent: "flex-end", gap: 6 }}>
                  <button
                    type="button"
                    disabled={customSaving}
                    onClick={() => setCustomFormOpen(false)}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    className="bp-primary"
                    disabled={customSaving || !customName.trim()}
                    onClick={() => void handleSaveCustomTemplate()}
                  >
                    {customSaving ? "保存中…" : "保存模板"}
                  </button>
                </div>
              </div>
            )}

            {loading && !templates.length && <p className="bp-muted">正在加载工位模板…</p>}
            {templates.map((tpl) => {
              const active = activeTemplate?.id === tpl.id;
              const matched = matchResult?.template_id === tpl.id;
              return (
                <div
                  key={tpl.id}
                  role="button"
                  tabIndex={0}
                  className={`ft-tpl-card${active ? " is-active" : ""}`}
                  onClick={() => selectTemplate(tpl)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      selectTemplate(tpl);
                    }
                  }}
                >
                  <div className="ft-tpl-card__top">
                    <div className="bp-chip-row">
                      <span className="bp-badge">{tpl.short_badge}</span>
                      {tpl.is_custom && <span className="bp-badge bp-badge--call">自定义</span>}
                    </div>
                    {matched && <span className="ft-auto-pill">已自动匹配</span>}
                  </div>
                  <strong>{tpl.name}</strong>
                  <small>{tpl.category}</small>
                  <p>{tpl.description}</p>
                  {tpl.is_custom && (
                    <div
                      className="bp-inline-row"
                      style={{ marginTop: 4, justifyContent: "flex-end", gap: 6 }}
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        className="bp-chip-btn"
                        style={{ fontSize: 11, padding: "1px 6px" }}
                        onClick={() => openEditCustomForm(tpl)}
                      >
                        编辑
                      </button>
                      {deleteConfirmId === tpl.id ? (
                        <>
                          <button
                            type="button"
                            className="bp-danger"
                            aria-label={`确认删除自定义模板 ${tpl.name}`}
                            style={{ fontSize: 11, padding: "1px 6px" }}
                            disabled={customSaving}
                            onClick={() => void handleDeleteCustomTemplate(tpl.id)}
                          >
                            确认删除
                          </button>
                          <button
                            type="button"
                            style={{ fontSize: 11, padding: "1px 6px" }}
                            onClick={() => setDeleteConfirmId(null)}
                          >
                            取消
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="bp-danger-ghost"
                          aria-label={`删除自定义模板 ${tpl.name}`}
                          style={{ fontSize: 11, padding: "1px 6px" }}
                          disabled={customSaving}
                          onClick={() => setDeleteConfirmId(tpl.id)}
                        >
                          删除
                        </button>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </aside>

          <div className="ft-config">
            {activeTemplate ? (
              <>
                <div className="ft-section-title">1. 创建 / 接入方式</div>
                <div className="ft-mode-row" role="radiogroup" aria-label="创建与配对模式">
                  <label
                    className={`ft-mode-opt${mode === "attach_existing" ? " is-active" : ""}${
                      physicalStations.length === 0 ? " is-disabled" : ""
                    }`}
                  >
                    <input
                      type="radio"
                      name="ft-mode"
                      disabled={physicalStations.length === 0}
                      checked={mode === "attach_existing"}
                      onChange={() => setMode("attach_existing")}
                    />
                    <div>
                      <strong>植入到已有工位</strong>
                      <small>
                        {physicalStations.length > 0
                          ? activeIsToolRest
                            ? "挂载纯工位互斥仲裁与 DInt ErrorID 步序（零运动控制）"
                            : activeIsWork
                              ? "挂载 00–40 通用作业步序到现有物理工位"
                              : "成套挂载 00–70 取料 + 放料双流程到现有工位"
                          : "当前尚无已生成工位，请先新建工位"}
                      </small>
                    </div>
                  </label>

                  {!activeIsWork && (
                    <>
                      <label className={`ft-mode-opt${mode === "pair" ? " is-active" : ""}`}>
                        <input
                          type="radio"
                          name="ft-mode"
                          checked={mode === "pair"}
                          onChange={() => setMode("pair")}
                        />
                        <div>
                          <strong>新建工位 + 配对执行器</strong>
                          <small>同步生成 S2H 工位、H2S 移栽执行器及取放双流程握手</small>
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
                          <strong>接入已有执行器（1对N）</strong>
                          <small>
                            {handCandidates.length > 0
                              ? "在已有机器人/执行器上挂接本工位的取放子流程"
                              : "当前工程尚无执行器工站"}
                          </small>
                        </div>
                      </label>
                    </>
                  )}

                  <label className={`ft-mode-opt${mode === "station_only" ? " is-active" : ""}`}>
                    <input
                      type="radio"
                      name="ft-mode"
                      checked={mode === "station_only"}
                      onChange={() => setMode("station_only")}
                    />
                    <div>
                      <strong>
                        {activeIsToolRest ? "新建独立工具休息/取放工位" : activeIsWork ? "新建独立作业工位" : "仅建工位本体步序"}
                      </strong>
                      <small>
                        {activeIsToolRest
                          ? "零运动控制，仅含在位/ToolID/Dock 与 Req/Allow/ErrorID 外部接口"
                          : activeIsWork
                            ? "新建标准 00–40 + 999 作业工位与裁剪后的 IO 元件"
                            : "生成取+放双流程工位骨架，暂不绑定远端执行器"}
                      </small>
                    </div>
                  </label>
                </div>

                {mode === "attach_existing" && physicalStations.length > 0 && (
                  <>
                    <div className="ft-inline-field">
                      <label htmlFor="ft-target-station-select">目标物理工位</label>
                      <select
                        id="ft-target-station-select"
                        value={targetStation}
                        onChange={(e) => setTargetStation(e.target.value)}
                      >
                        {physicalStations.map((st) => (
                          <option key={st.station} value={st.station}>
                            {st.station} · {st.name}
                          </option>
                        ))}
                      </select>
                    </div>
                    {!activeIsWork && (
                      <div className="ft-inline-field">
                        <label htmlFor="ft-existing-hand-select">配对执行器 / 机器人</label>
                        <select
                          id="ft-existing-hand-select"
                          value={handStation}
                          onChange={(e) => setHandStation(e.target.value)}
                        >
                          {physicalStations
                            .filter((st) => st.station !== targetStation)
                            .map((st) => (
                              <option key={st.station} value={st.station}>
                                {st.station} · {st.name}
                              </option>
                            ))}
                          <option value="none">仅本工位变量（不连执行器）</option>
                        </select>
                      </div>
                    )}
                  </>
                )}

                {!activeIsWork && mode === "attach_hand" && handCandidates.length > 0 && (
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

                {mode !== "attach_existing" && (
                  <div className="bp-inline-row" style={{ marginBottom: 10, gap: 16, flexWrap: "wrap" }}>
                    <label className="bp-inline-row" style={{ gap: 6 }}>
                      <span>同类实例数量</span>
                      <select
                        aria-label="同类实例数量"
                        value={instanceCount}
                        onChange={(e) => setInstanceCount(Number(e.target.value) || 1)}
                      >
                        {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                          <option key={n} value={n}>
                            {n} {n > 1 ? "台（共享逻辑多实例）" : "台（单工位）"}
                          </option>
                        ))}
                      </select>
                    </label>
                    {hasScheduler && (
                      <label className="bp-toggle-inline">
                        <input
                          type="checkbox"
                          checked={wireToScheduler}
                          onChange={(e) => setWireToScheduler(e.target.checked)}
                        />
                        <span>自动接入单元调度（连接调度站 Req/Done）</span>
                      </label>
                    )}
                  </div>
                )}

                <div className="ft-section-title">2. 硬件能力裁剪（消灭幽灵 IO）</div>
                {activeTemplate.capabilities.length === 0 ? (
                  <p className="bp-muted">该自定义模板保留原工站完整设备、变量与步序快照（无需额外能力裁剪）。</p>
                ) : (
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
                )}

                <div className="ft-section-title">3. 将植入的步序与 IO 预览</div>
                {preview ? (
                  <div className="ft-preview-box">
                    <div className="ft-preview-stats">
                      <span className="bp-badge">工位信号 {preview.station_io_count} 点</span>
                      {!activeIsWork && mode !== "station_only" && (
                        <>
                          <span className="bp-badge">执行器信号 {preview.hand_io_count} 点</span>
                          <span className="bp-badge bp-badge--call">
                            自动握手契约 {preview.handshake_ports} 路
                          </span>
                        </>
                      )}
                      {mode !== "attach_existing" && instanceCount > 1 && (
                        <span className="bp-badge bp-badge--ready">多实例 ×{instanceCount}</span>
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
              <p className="bp-muted">请选择一个标准工位模板</p>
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
            {busy ? "正在生成…" : "植入模板并生成提案"}
          </button>
        </footer>
      </section>
    </div>
  );
}
