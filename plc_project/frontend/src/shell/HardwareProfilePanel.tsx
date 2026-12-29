import { useEffect, useRef, useState } from "react";
import { requestPlc } from "../lib/plcGateway";
import {
  STATION_API,
  bindingExportDownloadUrl,
  deleteBinding,
  exportForBinding,
  listBindings,
  saveBinding,
  type HardwareBindingSavePayload,
  type HardwareBindingSpec,
  type HardwareController,
  type HardwareFitFinding,
  type HardwareFitReport,
  type HardwareSafetyChannel,
} from "../state/stationWorkspace";

export type { HardwareController, HardwareFitFinding, HardwareFitReport };

interface HardwareProfilePanelProps {
  projectId: string;
  specHash: string;
  onError: (msg: string) => void;
  onFitChange?: (fit: HardwareFitReport | null) => void;
}

const DEFAULT_SAFETY_CHANNEL: HardwareSafetyChannel = {
  logical_signal: "Safety.EStopOk",
  channel_type: "HARDWIRED_SAFETY_RELAY",
  physical_address: "",
  safety_module: "",
};

function cloneSafetyChannels(channels?: HardwareSafetyChannel[]): HardwareSafetyChannel[] {
  if (!channels || !channels.length) return [{ ...DEFAULT_SAFETY_CHANNEL }];
  return channels.map((ch) => ({
    ...ch,
    logical_signal: ch.logical_signal || "Safety.EStopOk",
    channel_type: ch.channel_type || "HARDWIRED_SAFETY_RELAY",
    physical_address: ch.physical_address || "",
    safety_module: ch.safety_module || "",
  }));
}

export function serializeSafetyChannels(channels: HardwareSafetyChannel[]): HardwareSafetyChannel[] {
  return channels
    .filter(
      (ch) =>
        Boolean(ch.physical_address?.trim()) ||
        Boolean(ch.safety_module?.trim()) ||
        (Boolean(ch.logical_signal?.trim()) && ch.logical_signal.trim() !== "Safety.EStopOk"),
    )
    .map((ch) => ({
      ...ch,
      logical_signal: ch.logical_signal.trim() || "Safety.EStopOk",
      channel_type: ch.channel_type || "HARDWIRED_SAFETY_RELAY",
      physical_address: ch.physical_address.trim(),
      safety_module: ch.safety_module || "",
    }));
}

export function buildBindingSavePayload(args: {
  target: string;
  displayName: string;
  controllerModelId: string;
  safetyChannels: HardwareSafetyChannel[];
  currentBinding?: (HardwareBindingSpec & { tasks?: unknown[] }) | undefined;
}): HardwareBindingSavePayload & Record<string, unknown> {
  const { target, displayName, controllerModelId, safetyChannels, currentBinding } = args;
  return {
    target,
    display_name: displayName,
    controller_model_id: controllerModelId,
    safety_channels: serializeSafetyChannels(safetyChannels),
    io_bindings: currentBinding?.io_bindings || {},
    ...(currentBinding?.profile ? { profile: currentBinding.profile } : {}),
    ...(currentBinding?.opcua ? { opcua: currentBinding.opcua } : {}),
    ...(currentBinding?.tasks ? { tasks: currentBinding.tasks } : {}),
  };
}

export function HardwareProfilePanel({ projectId, specHash, onError, onFitChange }: HardwareProfilePanelProps) {
  const [catalog, setCatalog] = useState<HardwareController[]>([]);
  const [modelId, setModelId] = useState("siemens_s7_1511");
  const [safetyChannels, setSafetyChannels] = useState<HardwareSafetyChannel[]>([{ ...DEFAULT_SAFETY_CHANNEL }]);
  const [fit, setFit] = useState<HardwareFitReport | null>(null);
  const [busy, setBusy] = useState(false);

  // 1xN 硬件绑定档状态
  const [bindings, setBindings] = useState<HardwareBindingSpec[]>([]);
  const [selectedBindingId, setSelectedBindingId] = useState<string>("__default__");
  const [newBindingId, setNewBindingId] = useState("");
  const [newBindingName, setNewBindingName] = useState("");
  const [bindingNotice, setBindingNotice] = useState("");
  const defaultProfileRef = useRef<{
    modelId: string;
    safetyChannels: HardwareSafetyChannel[];
  }>({
    modelId: "siemens_s7_1511",
    safetyChannels: [{ ...DEFAULT_SAFETY_CHANNEL }],
  });

  useEffect(() => {
    defaultProfileRef.current = {
      modelId: "siemens_s7_1511",
      safetyChannels: [{ ...DEFAULT_SAFETY_CHANNEL }],
    };
    setModelId("siemens_s7_1511");
    setSafetyChannels([{ ...DEFAULT_SAFETY_CHANNEL }]);
    setFit(null);
    onFitChange?.(null);
    setBindings([]);
    setSelectedBindingId("__default__");
    setNewBindingId("");
    setNewBindingName("");
    setBindingNotice("");
  }, [projectId, specHash]);

  useEffect(() => {
    let active = true;
    const encodedId = encodeURIComponent(projectId);
    async function load() {
      try {
        const [catRes, profRes, bindRes] = await Promise.all([
          requestPlc<{ controllers: HardwareController[] }>(`${STATION_API}/hardware/catalog`),
          requestPlc<{
            profile: {
              controller_model_id: string;
              safety_channels?: HardwareSafetyChannel[];
            };
          }>(`${STATION_API}/projects/${encodedId}/hardware/profile`),
          listBindings(projectId).catch(() => ({ bindings: [] as HardwareBindingSpec[] })),
        ]);
        if (!active) return;
        setCatalog(catRes.controllers || []);
        setBindings(bindRes.bindings || []);
        const loadedModel = profRes.profile?.controller_model_id || "siemens_s7_1511";
        const loadedChannels = cloneSafetyChannels(profRes.profile?.safety_channels);
        defaultProfileRef.current = {
          modelId: loadedModel,
          safetyChannels: cloneSafetyChannels(loadedChannels),
        };
        setModelId(loadedModel);
        setSafetyChannels(loadedChannels);
        if (specHash) {
          try {
            const fitRes = await requestPlc<{ fit: HardwareFitReport | null }>(
              `${STATION_API}/projects/${encodedId}/hardware/fit-check`,
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(profRes.profile || { controller_model_id: loadedModel, safety_channels: [] }),
              },
            );
            if (!active) return;
            const nextFit = fitRes.fit || null;
            setFit(nextFit);
            onFitChange?.(nextFit);
          } catch {
            // 未就绪时不阻断面板加载
          }
        }
      } catch (err) {
        if (active) onError(err instanceof Error ? err.message : String(err));
      }
    }
    if (projectId) void load();
    return () => {
      active = false;
    };
  }, [projectId, specHash]);

  async function saveAndCheck() {
    if (!projectId || busy) return;
    setBusy(true);
    setBindingNotice("");
    try {
      const nextChannels = serializeSafetyChannels(safetyChannels);
      if (selectedBindingId !== "__default__") {
        const currentBinding = bindings.find((b) => b.binding_id === selectedBindingId) as
          | (HardwareBindingSpec & { tasks?: unknown[] })
          | undefined;
        const target = selected?.target_family || currentBinding?.target || "siemens";
        const payload = buildBindingSavePayload({
          target,
          displayName: currentBinding?.display_name || selectedBindingId,
          controllerModelId: modelId,
          safetyChannels,
          currentBinding,
        });
        const res = await saveBinding(projectId, selectedBindingId, payload);
        setBindings((prev) => prev.map((b) => (b.binding_id === res.binding.binding_id ? res.binding : b)));
        const nextFit = res.fit || null;
        setFit(nextFit);
        onFitChange?.(nextFit);
        setBindingNotice(`已保存绑定档 ${res.binding.binding_id} 并更新 Fit Gate`);
      } else {
        const payload = {
          controller_model_id: modelId,
          profile_name: modelId,
          safety_channels: nextChannels,
        };
        const res = await requestPlc<{ fit: HardwareFitReport | null }>(
          `${STATION_API}/projects/${encodeURIComponent(projectId)}/hardware/profile`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          },
        );
        const nextFit = res.fit || null;
        defaultProfileRef.current = {
          modelId,
          safetyChannels: cloneSafetyChannels(nextChannels),
        };
        setFit(nextFit);
        onFitChange?.(nextFit);
      }
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  function handleSelectBinding(bindingId: string) {
    setSelectedBindingId(bindingId);
    setBindingNotice("");
    if (bindingId === "__default__") {
      const def = defaultProfileRef.current;
      setModelId(def.modelId);
      setSafetyChannels(cloneSafetyChannels(def.safetyChannels));
      return;
    }
    const found = bindings.find((b) => b.binding_id === bindingId);
    if (!found) return;
    if (found.controller_model_id) setModelId(found.controller_model_id);
    setSafetyChannels(cloneSafetyChannels(found.safety_channels));
  }

  async function handleCreateBinding() {
    if (!projectId || busy) return;
    const bid = newBindingId.trim();
    if (!bid) {
      onError("请先填写绑定档 ID（例如 codesys-line1）");
      return;
    }
    setBusy(true);
    setBindingNotice("");
    try {
      const target = selected?.target_family || "siemens";
      const nextChannels = serializeSafetyChannels(safetyChannels);
      const sourceBinding =
        selectedBindingId !== "__default__"
          ? (bindings.find((b) => b.binding_id === selectedBindingId) as
              | (HardwareBindingSpec & { tasks?: unknown[] })
              | undefined)
          : undefined;
      const payload: HardwareBindingSavePayload & Record<string, unknown> = {
        target,
        display_name: newBindingName.trim() || bid,
        controller_model_id: modelId,
        safety_channels: nextChannels,
        ...(sourceBinding?.profile ? { profile: sourceBinding.profile } : {}),
        ...(sourceBinding?.opcua ? { opcua: sourceBinding.opcua } : {}),
        ...(sourceBinding?.tasks ? { tasks: sourceBinding.tasks } : {}),
      };
      const res = await saveBinding(projectId, bid, payload);
      setBindings((prev) => [...prev.filter((b) => b.binding_id !== res.binding.binding_id), res.binding]);
      setSelectedBindingId(res.binding.binding_id);
      setNewBindingId("");
      setNewBindingName("");
      const nextFit = res.fit || null;
      setFit(nextFit);
      onFitChange?.(nextFit);
      setBindingNotice(`已创建 1xN 绑定档 ${res.binding.binding_id}`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteBinding() {
    if (!projectId || busy || selectedBindingId === "__default__") return;
    const deletingId = selectedBindingId;
    setBusy(true);
    setBindingNotice("");
    try {
      await deleteBinding(projectId, deletingId);
      setBindings((prev) => prev.filter((b) => b.binding_id !== deletingId));
      const def = defaultProfileRef.current;
      setSelectedBindingId("__default__");
      setModelId(def.modelId);
      setSafetyChannels(cloneSafetyChannels(def.safetyChannels));
      setBindingNotice(`已删除绑定档 ${deletingId}`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleExportBinding() {
    if (!projectId || busy || selectedBindingId === "__default__") return;
    setBusy(true);
    setBindingNotice("");
    try {
      await exportForBinding(projectId, selectedBindingId);
      setBindingNotice(`绑定档 ${selectedBindingId} 导出包已就绪，可点击右侧链接下载 ZIP`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const selected = catalog.find((c) => c.model_id === modelId);

  return (
    <div className="bp-card" style={{ border: "1px solid var(--line-subtle)", marginTop: 4 }} aria-label="硬件与平台绑定台">
      <div className="bp-card__header">
        <div>
          <span className="bp-eyebrow">1 份 AF-IR 蓝图 × N 份硬件绑定档</span>
          <h3>物理 PLC 控制器选型与安全通道隔离检查（H001–H007）</h3>
        </div>
        <button type="button" className="bp-primary" disabled={busy || !specHash} onClick={() => void saveAndCheck()}>
          {busy ? "校验中…" : "保存并执行 Fit Check"}
        </button>
      </div>

      <div className="bp-toolbar-inline" style={{ marginBottom: 12, flexWrap: "wrap", gap: 8 }}>
        <label className="bp-field" style={{ minWidth: 220 }}>
          <span>1xN 硬件绑定档</span>
          <select
            aria-label="1xN 硬件绑定档"
            value={selectedBindingId}
            disabled={busy}
            onChange={(e) => handleSelectBinding(e.target.value)}
          >
            <option value="__default__">默认单机配置 (hardware_profile)</option>
            {bindings.map((b) => (
              <option key={b.binding_id} value={b.binding_id}>
                {b.binding_id} · {b.display_name || b.target.toUpperCase()} ({b.controller_model_id})
              </option>
            ))}
          </select>
        </label>
        <input
          type="text"
          aria-label="新绑定档 ID"
          placeholder="新绑定档 ID（如 codesys-1）"
          value={newBindingId}
          disabled={busy}
          onChange={(e) => setNewBindingId(e.target.value)}
        />
        <input
          type="text"
          aria-label="新绑定档名称"
          placeholder="显示名称（可选）"
          value={newBindingName}
          disabled={busy}
          onChange={(e) => setNewBindingName(e.target.value)}
        />
        <button type="button" className="bp-chip-btn" disabled={busy || !newBindingId.trim()} onClick={() => void handleCreateBinding()}>
          + 新建绑定档
        </button>
        {selectedBindingId !== "__default__" && (
          <>
            <button type="button" className="bp-chip-btn" disabled={busy || !specHash} onClick={() => void handleExportBinding()}>
              生成绑定交付包
            </button>
            <a className="bp-chip-btn" href={bindingExportDownloadUrl(projectId, selectedBindingId)} download>
              下载绑定 ZIP
            </a>
            <button type="button" className="bp-danger-ghost" disabled={busy} onClick={() => void handleDeleteBinding()}>
              删除绑定档
            </button>
          </>
        )}
      </div>

      {bindingNotice && (
        <div className="bp-notice" role="status" style={{ marginBottom: 10 }}>
          <span>{bindingNotice}</span>
        </div>
      )}

      <div className="bp-std-node-grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", marginBottom: 12 }}>
        {catalog.map((ctrl) => (
          <button
            key={ctrl.model_id}
            type="button"
            className={`bp-std-node-btn${ctrl.model_id === modelId ? " is-active" : ""}`}
            style={{
              borderColor: ctrl.model_id === modelId ? "#1d4ed8" : undefined,
              background: ctrl.model_id === modelId ? "#eff6ff" : undefined,
            }}
            onClick={() => setModelId(ctrl.model_id)}
          >
            <small>{ctrl.vendor} · {ctrl.target_family.toUpperCase()} · {ctrl.delivery_level}</small>
            <strong>{ctrl.display_name}</strong>
            <span className="bp-muted" style={{ fontSize: 11 }}>
              {ctrl.fieldbus} · DI≤{ctrl.max_di} / DO≤{ctrl.max_do} / 轴≤{ctrl.max_axes}
            </span>
          </button>
        ))}
      </div>

      <div
        role="group"
        aria-label="安全通道独立绑定区"
        style={{
          border: "2px solid #eab308",
          background: "#fefce8",
          borderRadius: 6,
          padding: 10,
          marginBottom: 12,
        }}
      >
        <div className="bp-split-line" style={{ marginBottom: 6 }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: "#854d0e" }}>
            安全通道独立栏位（AF-05 / AF-16 只读隔离 · 严禁与普通 IO 混排）
          </div>
          <button
            type="button"
            className="bp-chip-btn"
            disabled={busy}
            onClick={() =>
              setSafetyChannels((prev) => [
                ...prev,
                {
                  logical_signal: "",
                  channel_type: "F_DI",
                  physical_address: "",
                  safety_module: "",
                },
              ])
            }
          >
            + 添加安全通道
          </button>
        </div>
        <div style={{ display: "grid", gap: 8 }}>
          {safetyChannels.map((ch, idx) => (
            <div key={idx} className="bp-node-inspector__grid" style={{ alignItems: "end" }}>
              <label>
                <span>逻辑安全信号</span>
                <input
                  aria-label={`逻辑安全信号 ${idx + 1}`}
                  value={ch.logical_signal}
                  placeholder="Safety.EStopOk"
                  disabled={busy}
                  onChange={(e) =>
                    setSafetyChannels((prev) =>
                      prev.map((row, i) => (i === idx ? { ...row, logical_signal: e.target.value } : row)),
                    )
                  }
                />
              </label>
              <label>
                <span>通道类型</span>
                <select
                  aria-label={`通道类型 ${idx + 1}`}
                  value={ch.channel_type}
                  disabled={busy}
                  onChange={(e) =>
                    setSafetyChannels((prev) =>
                      prev.map((row, i) => (i === idx ? { ...row, channel_type: e.target.value } : row)),
                    )
                  }
                >
                  <option value="HARDWIRED_SAFETY_RELAY">硬线安全继电器反馈</option>
                  <option value="F_DI">安全模块 F_DI（需 F-CPU）</option>
                  <option value="F_DO">安全模块 F_DO（需 F-CPU）</option>
                  <option value="PROFISAFE">PROFIsafe 安全报文</option>
                </select>
              </label>
              <label>
                <span>物理地址</span>
                <input
                  aria-label={`安全物理地址 ${idx + 1}`}
                  value={ch.physical_address}
                  placeholder={selected?.target_family === "codesys" ? "%IX0.0" : "%I0.0"}
                  disabled={busy}
                  onChange={(e) =>
                    setSafetyChannels((prev) =>
                      prev.map((row, i) => (i === idx ? { ...row, physical_address: e.target.value } : row)),
                    )
                  }
                />
              </label>
              <label>
                <span>安全模块说明</span>
                <input
                  aria-label={`安全模块说明 ${idx + 1}`}
                  value={ch.safety_module || ""}
                  disabled={busy}
                  onChange={(e) =>
                    setSafetyChannels((prev) =>
                      prev.map((row, i) => (i === idx ? { ...row, safety_module: e.target.value } : row)),
                    )
                  }
                />
              </label>
              {safetyChannels.length > 1 && (
                <button
                  type="button"
                  className="bp-danger-ghost"
                  aria-label={`删除安全通道 ${idx + 1}`}
                  disabled={busy}
                  onClick={() => setSafetyChannels((prev) => prev.filter((_, i) => i !== idx))}
                >
                  ×
                </button>
              )}
            </div>
          ))}
        </div>
      </div>

      {selectedBindingId !== "__default__" && (() => {
        const cur = bindings.find((b) => b.binding_id === selectedBindingId) as
          | (HardwareBindingSpec & { tasks?: { name?: string; interval?: string }[] })
          | undefined;
        if (!cur) return null;
        const hasPreserved =
          (cur.tasks && cur.tasks.length > 0) ||
          (cur.profile && Object.keys(cur.profile).length > 0) ||
          (cur.opcua && Boolean((cur.opcua as { endpoint?: string }).endpoint));
        if (!hasPreserved) return null;
        return (
          <div className="bp-muted" style={{ fontSize: 12, marginBottom: 10 }}>
            已保留绑定档附加配置：
            {cur.tasks?.length ? ` 任务 ${cur.tasks.map((t) => `${t.name || "Task"}(${t.interval || ""})`).join("、")}` : ""}
            {cur.profile && Object.keys(cur.profile).length ? ` · Profile 键 ${Object.keys(cur.profile).join(", ")}` : ""}
            {cur.opcua && (cur.opcua as { endpoint?: string }).endpoint ? ` · OPC UA ${(cur.opcua as { endpoint?: string }).endpoint}` : ""}
          </div>
        );
      })()}

      {fit && (
        <div>
          <div className="bp-kpi-strip">
            <div className="bp-kpi">
              <span>Fit Gate 结论</span>
              <strong className={fit.passed ? "bp-text-ok" : "bp-text-err"}>
                {fit.passed ? "通过" : "存在阻塞项"}
              </strong>
            </div>
            <div className="bp-kpi">
              <span>锁定目标后端</span>
              <strong>{fit.target_family.toUpperCase()} ({fit.delivery_level})</strong>
            </div>
            <div className="bp-kpi">
              <span>DI / DO 占用</span>
              <strong>{fit.usage.di}/{fit.usage.max_di} · {fit.usage.do}/{fit.usage.max_do}</strong>
            </div>
            <div className="bp-kpi">
              <span>未绑定信号</span>
              <strong>{fit.usage.unbound}</strong>
            </div>
          </div>

          {fit.findings.length > 0 && (
            <ul style={{ margin: "10px 0 0", paddingLeft: 18, fontSize: 12 }}>
              {fit.findings.map((f, i) => (
                <li
                  key={i}
                  style={{
                    color: f.severity === "error" ? "#b91c1c" : f.severity === "warn" ? "#b45309" : "#374151",
                  }}
                >
                  <code>{f.code}</code>：{f.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
