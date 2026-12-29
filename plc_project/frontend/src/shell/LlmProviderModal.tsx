import { useCallback, useEffect, useMemo, useState } from "react";
import "../styles/blueprint.css";
import {
  BUILTIN_LLM_PRESETS,
  LLM_PROTOCOLS,
  LLM_ROLES,
  activateLlmProvider,
  createLlmProvider,
  deleteLlmProvider,
  discoverLlmModels,
  fetchLlmPresets,
  fetchLlmProvidersSnapshot,
  formatKeyStatusLabel,
  formatLlmError,
  testLlmProvider,
  updateLlmProvider,
  type LlmPreset,
  type LlmProtocol,
  type LlmProvider,
  type LlmProviderInput,
  type LlmRole,
  type LlmSecretMode,
  type LlmTestConnectionResult,
} from "../state/llmProviders";
import { fetchLlmStatus, type LlmStatus } from "../state/stationWorkspace";

export interface LlmProviderModalProps {
  open: boolean;
  onClose: () => void;
  llmStatus?: LlmStatus | null;
  onStatusUpdated?: (status: LlmStatus | null, providers: LlmProvider[]) => void;
}

interface ProviderFormState {
  preset_id: string;
  name: string;
  protocol: LlmProtocol;
  base_url: string;
  model: string;
  secret_mode: LlmSecretMode;
  api_key_env: string;
  allow_lan: boolean;
  role_bindings: LlmRole[];
  discovered_models: string[];
}

function formFromPreset(preset: LlmPreset, previousPresetName?: string, currentName?: string): ProviderFormState {
  const keepCustomName =
    Boolean(currentName?.trim()) && Boolean(previousPresetName) && currentName?.trim() !== previousPresetName;
  return {
    preset_id: preset.id,
    name: keepCustomName ? currentName!.trim() : preset.name,
    protocol: preset.protocol,
    base_url: preset.base_url,
    model: preset.default_model,
    secret_mode: preset.secret_mode,
    api_key_env: preset.default_env_var || "",
    allow_lan: false,
    role_bindings: ["default"],
    discovered_models: preset.models || [],
  };
}

function formFromProvider(provider: LlmProvider): ProviderFormState {
  return {
    preset_id: provider.preset_id || "custom_openai",
    name: provider.name,
    protocol: provider.protocol,
    base_url: provider.base_url,
    model: provider.model,
    secret_mode: provider.secret_mode,
    api_key_env: provider.api_key_env || "",
    allow_lan: Boolean(provider.allow_lan),
    role_bindings: provider.role_bindings.length ? provider.role_bindings : provider.is_active ? ["default"] : [],
    discovered_models: provider.discovered_models || [],
  };
}

export function LlmProviderModal({
  open,
  onClose,
  llmStatus,
  onStatusUpdated,
}: LlmProviderModalProps) {
  const [presets, setPresets] = useState<LlmPreset[]>(BUILTIN_LLM_PRESETS);
  const [providers, setProviders] = useState<LlmProvider[]>([]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<ProviderFormState>(() => formFromPreset(BUILTIN_LLM_PRESETS[0]));
  // Write-only API key input; NEVER prefilled from saved provider
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [testResult, setTestResult] = useState<LlmTestConnectionResult | null>(null);

  const editingProvider = useMemo(
    () => (editingId ? providers.find((p) => p.id === editingId) || null : null),
    [editingId, providers],
  );

  const selectedPreset = useMemo(
    () => presets.find((p) => p.id === form.preset_id) || presets[0] || BUILTIN_LLM_PRESETS[0],
    [presets, form.preset_id],
  );

  const availableModelOptions = useMemo(() => {
    const merged = new Set<string>();
    for (const m of form.discovered_models) {
      if (m.trim()) merged.add(m.trim());
    }
    for (const m of selectedPreset?.models || []) {
      if (m.trim()) merged.add(m.trim());
    }
    if (form.model.trim()) merged.add(form.model.trim());
    return Array.from(merged);
  }, [form.discovered_models, selectedPreset, form.model]);

  const syncWorkspaceStatus = useCallback(
    async (latestProviders?: LlmProvider[]) => {
      const [statusRes, snapRes] = await Promise.all([
        fetchLlmStatus().catch(() => null),
        latestProviders ? Promise.resolve({ providers: latestProviders }) : fetchLlmProvidersSnapshot().catch(() => null),
      ]);
      const nextProviders = snapRes ? snapRes.providers : providers;
      if (snapRes) setProviders(nextProviders);
      onStatusUpdated?.(statusRes, nextProviders);
    },
    [onStatusUpdated, providers],
  );

  const loadInitialData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [loadedPresets, snap] = await Promise.all([
        fetchLlmPresets().catch(() => BUILTIN_LLM_PRESETS),
        fetchLlmProvidersSnapshot(),
      ]);
      setPresets(loadedPresets.length ? loadedPresets : BUILTIN_LLM_PRESETS);
      setProviders(snap.providers);
      const active = snap.providers.find((p) => p.is_active) || snap.providers[0] || null;
      if (active) {
        setEditingId(active.id);
        setForm(formFromProvider(active));
      } else {
        setEditingId(null);
        setForm(formFromPreset(loadedPresets[0] || BUILTIN_LLM_PRESETS[0]));
      }
      setApiKeyInput("");
      setTestResult(null);
    } catch (caught) {
      setError(formatLlmError(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setNotice("");
    setError("");
    setTestResult(null);
    setApiKeyInput("");
    void loadInitialData();
  }, [open, loadInitialData]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !saving && !discovering && !testing) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, saving, discovering, testing, onClose]);

  if (!open) return null;

  const busy = loading || saving || discovering || testing;

  function handleSelectPreset(preset: LlmPreset) {
    const prevPreset = presets.find((p) => p.id === form.preset_id);
    setForm((prev) => ({
      ...formFromPreset(preset, prevPreset?.name, editingId ? prev.name : ""),
      // Keep role_bindings on edit
      role_bindings: editingId ? prev.role_bindings : ["default"],
    }));
    setTestResult(null);
    setError("");
    setNotice(`已载入预设「${preset.name}」参数，请按需补充模型或密钥。`);
  }

  function handleStartNewProvider() {
    setEditingId(null);
    setApiKeyInput("");
    setTestResult(null);
    setError("");
    setNotice("");
    const firstPreset = presets[0] || BUILTIN_LLM_PRESETS[0];
    setForm(formFromPreset(firstPreset));
  }

  function handleEditProvider(provider: LlmProvider) {
    setEditingId(provider.id);
    setForm(formFromProvider(provider));
    setApiKeyInput("");
    setTestResult(null);
    setError("");
    setNotice("");
  }

  function toggleRole(role: LlmRole) {
    setForm((prev) => {
      const exists = prev.role_bindings.includes(role);
      const next = exists
        ? prev.role_bindings.filter((r) => r !== role)
        : [...prev.role_bindings, role];
      return { ...prev, role_bindings: next };
    });
  }

  function buildSavePayload(activateAfterSave = false): LlmProviderInput {
    const trimmedKey = apiKeyInput.trim();
    return {
      name: form.name.trim() || selectedPreset?.name || "LLM Provider",
      preset_id: form.preset_id,
      protocol: form.protocol,
      base_url: form.base_url.trim(),
      model: form.model.trim(),
      secret_mode: form.secret_mode,
      ...(form.secret_mode === "keychain" && trimmedKey ? { api_key: trimmedKey } : {}),
      api_key_env: form.secret_mode === "env_var" ? form.api_key_env.trim() : "",
      allow_lan: Boolean(form.allow_lan),
      ...(activateAfterSave ? { is_active: true } : {}),
      role_bindings: form.role_bindings,
      discovered_models: form.discovered_models,
    };
  }

  async function handleSave(activateAfterSave = false) {
    if (!form.base_url.trim()) {
      setError("请填写 Base URL。");
      return;
    }
    if (!form.model.trim()) {
      setError("请填写或选择默认模型名称。");
      return;
    }
    if (form.secret_mode === "env_var" && !form.api_key_env.trim()) {
      setError("环境变量模式下请填写环境变量名称（如 DEEPSEEK_API_KEY）。");
      return;
    }

    setSaving(true);
    setError("");
    setNotice("");
    try {
      const payload = buildSavePayload(activateAfterSave);
      let saved: LlmProvider;
      if (editingId) {
        saved = await updateLlmProvider(editingId, payload);
      } else {
        saved = await createLlmProvider(payload);
      }
      if (activateAfterSave && saved.id && !saved.is_active) {
        saved = await activateLlmProvider(saved.id, form.role_bindings);
      }
      setApiKeyInput("");
      const snap = await fetchLlmProvidersSnapshot();
      setProviders(snap.providers);
      const refreshedSaved = snap.providers.find((p) => p.id === saved.id) || saved;
      setEditingId(refreshedSaved.id);
      setForm(formFromProvider(refreshedSaved));
      await syncWorkspaceStatus(snap.providers);
      setNotice(
        activateAfterSave
          ? `已保存并启用「${refreshedSaved.name} · ${refreshedSaved.model}」`
          : `已保存配置「${refreshedSaved.name}」`,
      );
    } catch (caught) {
      setError(formatLlmError(caught));
    } finally {
      setSaving(false);
    }
  }

  async function handleActivate(provider: LlmProvider) {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const rolesToBind: LlmRole[] =
        editingId === provider.id && form.role_bindings.length
          ? form.role_bindings
          : provider.role_bindings.length
            ? provider.role_bindings
            : ["default"];
      await activateLlmProvider(provider.id, rolesToBind);
      const snap = await fetchLlmProvidersSnapshot();
      setProviders(snap.providers);
      if (editingId === provider.id) {
        const updated = snap.providers.find((p) => p.id === provider.id);
        if (updated) setForm(formFromProvider(updated));
      }
      await syncWorkspaceStatus(snap.providers);
      setNotice(`已切换当前启用模型为「${provider.name} · ${provider.model}」`);
    } catch (caught) {
      setError(formatLlmError(caught));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(provider: LlmProvider) {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      await deleteLlmProvider(provider.id);
      const snap = await fetchLlmProvidersSnapshot();
      setProviders(snap.providers);
      if (editingId === provider.id) {
        const fallback = snap.providers.find((p) => p.is_active) || snap.providers[0] || null;
        if (fallback) {
          setEditingId(fallback.id);
          setForm(formFromProvider(fallback));
        } else {
          setEditingId(null);
          setForm(formFromPreset(presets[0] || BUILTIN_LLM_PRESETS[0]));
        }
        setApiKeyInput("");
        setTestResult(null);
      }
      await syncWorkspaceStatus(snap.providers);
      setNotice(`已删除配置「${provider.name}」`);
    } catch (caught) {
      setError(formatLlmError(caught));
    } finally {
      setSaving(false);
    }
  }

  async function handleDiscoverModels() {
    if (!form.base_url.trim()) {
      setError("请先填写 Base URL 再拉取模型列表。");
      return;
    }
    setDiscovering(true);
    setError("");
    setNotice("");
    try {
      const trimmedKey = apiKeyInput.trim();
      const res = await discoverLlmModels({
        ...(editingId ? { provider_id: editingId } : {}),
        preset_id: form.preset_id,
        protocol: form.protocol,
        base_url: form.base_url.trim(),
        secret_mode: form.secret_mode,
        ...(form.secret_mode === "keychain" && trimmedKey ? { api_key: trimmedKey } : {}),
        ...(form.secret_mode === "env_var" && form.api_key_env.trim()
          ? { api_key_env: form.api_key_env.trim() }
          : {}),
        allow_lan: Boolean(form.allow_lan),
      });
      setForm((prev) => ({
        ...prev,
        discovered_models: res.models,
        model: prev.model.trim() || res.models[0] || "",
      }));
      setNotice(
        res.models.length > 0
          ? `已获取 ${res.models.length} 个可用模型，点击下方模型标签即可填入。`
          : "接口可达，但未返回模型列表，可手动输入模型名称。",
      );
    } catch (caught) {
      setError(formatLlmError(caught));
    } finally {
      setDiscovering(false);
    }
  }

  async function handleTestConnection() {
    if (!form.base_url.trim()) {
      setError("请先填写 Base URL 再测试连接。");
      return;
    }
    if (!form.model.trim()) {
      setError("请先填写模型名称再测试连接。");
      return;
    }
    setTesting(true);
    setError("");
    setNotice("");
    setTestResult(null);
    try {
      const trimmedKey = apiKeyInput.trim();
      const res = await testLlmProvider({
        ...(editingId ? { provider_id: editingId } : {}),
        preset_id: form.preset_id,
        protocol: form.protocol,
        base_url: form.base_url.trim(),
        model: form.model.trim(),
        secret_mode: form.secret_mode,
        ...(form.secret_mode === "keychain" && trimmedKey ? { api_key: trimmedKey } : {}),
        ...(form.secret_mode === "env_var" && form.api_key_env.trim()
          ? { api_key_env: form.api_key_env.trim() }
          : {}),
        allow_lan: Boolean(form.allow_lan),
        check_json_mode: true,
      });
      setTestResult(res);
      if (!res.ok && res.error) {
        setError(res.error);
      }
    } catch (caught) {
      const msg = formatLlmError(caught);
      setError(msg);
      setTestResult({
        ok: false,
        reachable: false,
        latency_ms: null,
        model: form.model.trim(),
        protocol: form.protocol,
        json_mode_ok: null,
        message: msg,
        error: msg,
      });
    } finally {
      setTesting(false);
    }
  }

  return (
    <div
      className="bp-llm-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <section
        className="bp-llm-modal"
        role="dialog"
        aria-modal="true"
        aria-label="LLM 模型与服务配置"
      >
        <header className="bp-llm-modal__head">
          <div>
            <span className="bp-eyebrow">LLM PROVIDER VAULT · 多模型网关配置</span>
            <h2>配置外部或本地大模型</h2>
            <p className="bp-muted">
              {llmStatus?.configured
                ? `当前已连接：${llmStatus.model}（${llmStatus.base_url || "自定义端点"}）`
                : "当前为离线规则模式；配置并启用任意模型即可开启 AI 语义分析与对话修订。"}
            </p>
          </div>
          <div className="bp-llm-modal__head-actions">
            <button type="button" className="bp-chip-btn" disabled={busy} onClick={handleStartNewProvider}>
              + 新建配置
            </button>
            <button
              type="button"
              aria-label="关闭 LLM 配置窗口"
              disabled={busy}
              onClick={onClose}
            >
              × 关闭
            </button>
          </div>
        </header>

        <div className="bp-llm-modal__body">
          {/* Left Column: Saved Providers List */}
          <aside className="bp-llm-sidebar" aria-label="已保存模型配置列表">
            <div className="bp-llm-section-head">
              <h3>已保存配置 ({providers.length})</h3>
              <button
                type="button"
                className="bp-chip-btn"
                disabled={busy}
                onClick={() => void loadInitialData()}
              >
                刷新
              </button>
            </div>

            {loading ? (
              <p className="bp-muted">正在读取模型配置…</p>
            ) : providers.length === 0 ? (
              <div className="bp-mini-card">
                <strong>尚未保存任何模型配置</strong>
                <span className="bp-muted">
                  在右侧选择预设（如 DeepSeek、Ollama 免密钥、OpenAI 或自定义网关），测试连接并保存即可启用。
                </span>
              </div>
            ) : (
              <div className="bp-llm-provider-list">
                {providers.map((item) => {
                  const isEditing = editingId === item.id;
                  return (
                    <article
                      key={item.id}
                      className={`bp-llm-provider-card${item.is_active ? " is-active" : ""}${
                        isEditing ? " is-editing" : ""
                      }`}
                    >
                      <div className="bp-llm-provider-card__top">
                        <div className="bp-llm-provider-card__title">
                          <strong>{item.name}</strong>
                          <code className="bp-muted">{item.model}</code>
                        </div>
                        {item.is_active ? (
                          <span className="bp-pill bp-pill--ok">当前启用</span>
                        ) : (
                          <span className="bp-pill bp-pill--muted">备用</span>
                        )}
                      </div>

                      <div className="bp-llm-provider-card__meta">
                        <span className="bp-badge">{item.protocol}</span>
                        <span className="bp-badge" data-testid={`provider-key-badge-${item.id}`}>
                          {formatKeyStatusLabel(item)}
                        </span>
                        {item.allow_lan && <span className="bp-pill bp-pill--warn">LAN</span>}
                        {item.role_bindings.map((role) => (
                          <span key={role} className="bp-pill bp-pill--accent">
                            {role}
                          </span>
                        ))}
                      </div>

                      <div className="bp-muted" style={{ fontSize: 11.5, overflowWrap: "anywhere" }}>
                        {item.base_url}
                      </div>

                      <div className="bp-llm-provider-card__ops">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleEditProvider(item)}
                        >
                          编辑
                        </button>
                        {!item.is_active && (
                          <button
                            type="button"
                            className="bp-primary"
                            disabled={busy}
                            onClick={() => void handleActivate(item)}
                          >
                            设为启用
                          </button>
                        )}
                        <button
                          type="button"
                          className="bp-danger-ghost"
                          disabled={busy}
                          onClick={() => void handleDelete(item)}
                        >
                          删除
                        </button>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </aside>

          {/* Right Column: Presets + Editor Form */}
          <div className="bp-llm-editor">
            {error && (
              <div className="bp-error" role="alert">
                <div className="bp-error__main">
                  <span>{error}</span>
                  <button type="button" onClick={() => setError("")} aria-label="关闭错误提示">
                    ×
                  </button>
                </div>
              </div>
            )}

            {notice && (
              <div className="bp-notice" role="status">
                <span>{notice}</span>
                <button type="button" onClick={() => setNotice("")} aria-label="关闭提示">
                  ×
                </button>
              </div>
            )}

            {testResult && (
              <div
                className={`bp-llm-test-banner${testResult.ok ? "" : " is-fail"}`}
                role="status"
                aria-label="连接测试结果"
              >
                <div className="bp-chip-row" style={{ justifyContent: "space-between" }}>
                  <strong>{testResult.ok ? "连接测试通过" : "连接测试失败"}</strong>
                  <div className="bp-chip-row">
                    {testResult.latency_ms !== null && (
                      <span className="bp-badge">延迟 {testResult.latency_ms} ms</span>
                    )}
                    {testResult.json_mode_ok !== null && (
                      <span className={`bp-pill ${testResult.json_mode_ok ? "bp-pill--ok" : "bp-pill--warn"}`}>
                        {testResult.json_mode_ok ? "JSON 模式正常" : "JSON 模式受限"}
                      </span>
                    )}
                  </div>
                </div>
                <span>{testResult.message}</span>
                {testResult.json_mode_detail && (
                  <small>{testResult.json_mode_detail}</small>
                )}
              </div>
            )}

            <div>
              <div className="bp-llm-section-head" style={{ marginBottom: 8 }}>
                <h3>快速预设（{presets.length} 种）</h3>
                <span className="bp-muted" style={{ fontSize: 12 }}>
                  点击预设自动填充协议、Base URL 与默认模型
                </span>
              </div>
              <div className="bp-llm-presets-grid" role="group" aria-label="模型预设列表">
                {presets.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    data-preset-id={preset.id}
                    aria-pressed={form.preset_id === preset.id}
                    className={`bp-llm-preset-card${form.preset_id === preset.id ? " is-selected" : ""}`}
                    disabled={busy}
                    onClick={() => handleSelectPreset(preset)}
                  >
                    <strong>{preset.name}</strong>
                    <small>{preset.protocol}</small>
                  </button>
                ))}
              </div>
            </div>

            <div className="bp-llm-form-grid">
              <label className="bp-field">
                <span>配置名称 (Provider Name)</span>
                <input
                  type="text"
                  aria-label="配置名称"
                  value={form.name}
                  disabled={busy}
                  placeholder="例如：公司 DeepSeek / 本地 Ollama"
                  onChange={(e) => setForm((prev) => ({ ...prev, name: e.target.value }))}
                />
              </label>

              <label className="bp-field">
                <span>协议类型 (Protocol)</span>
                <select
                  aria-label="协议类型"
                  value={form.protocol}
                  disabled={busy}
                  onChange={(e) =>
                    setForm((prev) => ({ ...prev, protocol: e.target.value as LlmProtocol }))
                  }
                >
                  {LLM_PROTOCOLS.map((proto) => (
                    <option key={proto.value} value={proto.value}>
                      {proto.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="bp-field is-span-2">
                <span>接口地址 (Base URL)</span>
                <input
                  type="url"
                  aria-label="接口地址"
                  value={form.base_url}
                  disabled={busy}
                  placeholder="https://api.deepseek.com/v1"
                  onChange={(e) => setForm((prev) => ({ ...prev, base_url: e.target.value }))}
                />
              </label>

              <div className="bp-field is-span-2">
                <span>模型名称 (Model)</span>
                <div className="bp-llm-inline-row">
                  <input
                    type="text"
                    aria-label="模型名称"
                    value={form.model}
                    disabled={busy}
                    placeholder="如 deepseek-chat / qwen2.5:14b"
                    onChange={(e) => setForm((prev) => ({ ...prev, model: e.target.value }))}
                  />
                  {availableModelOptions.length > 0 && (
                    <select
                      aria-label="从已发现模型中选择"
                      value={availableModelOptions.includes(form.model) ? form.model : ""}
                      disabled={busy}
                      onChange={(e) => {
                        if (e.target.value) setForm((prev) => ({ ...prev, model: e.target.value }));
                      }}
                    >
                      <option value="">选择候选模型…</option>
                      {availableModelOptions.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  )}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleDiscoverModels()}
                  >
                    {discovering ? "拉取中…" : "拉取模型"}
                  </button>
                </div>

                {form.discovered_models.length > 0 && (
                  <div className="bp-llm-model-chips" aria-label="可用模型候选标签">
                    {form.discovered_models.map((modelId) => (
                      <button
                        key={modelId}
                        type="button"
                        className={form.model === modelId ? "bp-chip-btn is-active" : "bp-chip-btn"}
                        disabled={busy}
                        onClick={() => setForm((prev) => ({ ...prev, model: modelId }))}
                      >
                        {modelId}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="bp-field is-span-2">
                <span>角色绑定 (Role Bindings)</span>
                <div className="bp-llm-role-strip">
                  {LLM_ROLES.map((role) => {
                    const checked = form.role_bindings.includes(role.value);
                    return (
                      <label
                        key={role.value}
                        className={`bp-llm-role-chip${checked ? " is-checked" : ""}`}
                        title={role.description}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={busy}
                          onChange={() => toggleRole(role.value)}
                        />
                        <span>{role.label}</span>
                      </label>
                    );
                  })}
                </div>
              </div>

              <div className="bp-llm-security-box is-span-2">
                <div className="bp-llm-section-head">
                  <strong style={{ fontSize: 12.5 }}>凭据与网络安全</strong>
                  {editingProvider && (editingProvider.has_secret || editingProvider.masked_key) && (
                    <span className="bp-pill bp-pill--ok" data-testid="editing-masked-key">
                      已存密钥：{editingProvider.masked_key || "****"}
                    </span>
                  )}
                </div>

                <div className="bp-llm-secret-modes" role="group" aria-label="密钥存储方式">
                  <button
                    type="button"
                    className={form.secret_mode === "keychain" ? "bp-chip-btn is-active" : "bp-chip-btn"}
                    disabled={busy}
                    onClick={() => setForm((prev) => ({ ...prev, secret_mode: "keychain" }))}
                  >
                    系统凭据库 (keychain)
                  </button>
                  <button
                    type="button"
                    className={form.secret_mode === "env_var" ? "bp-chip-btn is-active" : "bp-chip-btn"}
                    disabled={busy}
                    onClick={() => setForm((prev) => ({ ...prev, secret_mode: "env_var" }))}
                  >
                    环境变量 (env_var)
                  </button>
                  <button
                    type="button"
                    className={form.secret_mode === "none" ? "bp-chip-btn is-active" : "bp-chip-btn"}
                    disabled={busy}
                    onClick={() => {
                      setApiKeyInput("");
                      setForm((prev) => ({ ...prev, secret_mode: "none" }));
                    }}
                  >
                    免密钥 (none)
                  </button>
                </div>

                {form.secret_mode === "keychain" && (
                  <label className="bp-field">
                    <span>
                      API Key（写入本机凭据库，绝不写入仓库文件；编辑时留空则保留原密钥）
                    </span>
                    <input
                      type="password"
                      aria-label="API Key"
                      autoComplete="new-password"
                      value={apiKeyInput}
                      disabled={busy}
                      placeholder={
                        editingProvider?.has_secret
                          ? `已保存 (${editingProvider.masked_key || "****"})，留空保持不变`
                          : "输入 API Key，例如 sk-..."
                      }
                      onChange={(e) => setApiKeyInput(e.target.value)}
                    />
                  </label>
                )}

                {form.secret_mode === "env_var" && (
                  <label className="bp-field">
                    <span>环境变量名 (api_key_env)</span>
                    <input
                      type="text"
                      aria-label="环境变量名"
                      value={form.api_key_env}
                      disabled={busy}
                      placeholder="例如 DEEPSEEK_API_KEY"
                      onChange={(e) => setForm((prev) => ({ ...prev, api_key_env: e.target.value }))}
                    />
                  </label>
                )}

                {form.secret_mode === "none" && (
                  <p className="bp-muted" style={{ fontSize: 12 }}>
                    免密钥模式（Keyless）：适用于本机 Ollama / vLLM 等无需鉴权的模型服务。
                  </p>
                )}

                <label className="bp-toggle-inline">
                  <input
                    type="checkbox"
                    aria-label="允许访问局域网内网地址"
                    checked={form.allow_lan}
                    disabled={busy}
                    onChange={(e) => setForm((prev) => ({ ...prev, allow_lan: e.target.checked }))}
                  />
                  <span>
                    允许访问局域网 / 内网 IP (allow_lan) — 默认阻止私有网段与云元数据 IP，仅连接内网推理节点时勾选
                  </span>
                </label>
              </div>
            </div>
          </div>
        </div>

        <footer className="bp-llm-modal__foot">
          <div className="bp-chip-row">
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleTestConnection()}
            >
              {testing ? "测试中…" : "测试连接"}
            </button>
            {editingProvider && (
              <button
                type="button"
                className="bp-danger-ghost"
                disabled={busy}
                onClick={() => void handleDelete(editingProvider)}
              >
                删除当前配置
              </button>
            )}
          </div>
          <div className="bp-chip-row">
            <button type="button" disabled={busy} onClick={onClose}>
              取消
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleSave(false)}
            >
              {saving ? "保存中…" : editingId ? "更新配置" : "保存配置"}
            </button>
            <button
              type="button"
              className="bp-primary"
              disabled={busy}
              onClick={() => void handleSave(true)}
            >
              {saving ? "处理中…" : editingId ? "保存并设为启用" : "保存并启用"}
            </button>
          </div>
        </footer>
      </section>
    </div>
  );
}
