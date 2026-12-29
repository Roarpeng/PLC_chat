import { GatewayError, requestPlc } from "../lib/plcGateway";

export const LLM_API = "/api/v1/plc/llm";

export type LlmProtocol = "openai_compatible" | "anthropic" | "gemini" | "ollama";
export type LlmSecretMode = "keychain" | "env_var" | "none";
export type LlmRole = "default" | "fast" | "reasoning";

export const LLM_PROTOCOLS: { value: LlmProtocol; label: string; hint: string }[] = [
  { value: "openai_compatible", label: "OpenAI 兼容 (OpenAI Compatible)", hint: "POST /chat/completions · Bearer Token" },
  { value: "anthropic", label: "Anthropic Claude (/v1/messages)", hint: "POST /v1/messages · x-api-key" },
  { value: "gemini", label: "Google Gemini (generateContent)", hint: "POST /models/{model}:generateContent" },
  { value: "ollama", label: "Ollama (/api/chat)", hint: "POST /api/chat · 本地免密钥" },
];

export const LLM_ROLES: { value: LlmRole; label: string; description: string }[] = [
  { value: "default", label: "默认 (default)", description: "通用工艺分析、对话修改与命名" },
  { value: "fast", label: "快速 (fast)", description: "轻量补全、意图预判与批量映射" },
  { value: "reasoning", label: "深度推理 (reasoning)", description: "复杂互锁推导、异常诊断与审查" },
];

export interface LlmPreset {
  id: string;
  name: string;
  protocol: LlmProtocol;
  base_url: string;
  default_model: string;
  models: string[];
  secret_mode: LlmSecretMode;
  default_env_var: string;
  allow_lan: boolean;
  description: string;
}

export interface LlmProvider {
  id: string;
  name: string;
  preset_id: string;
  protocol: LlmProtocol;
  base_url: string;
  model: string;
  secret_mode: LlmSecretMode;
  api_key_env: string;
  allow_lan: boolean;
  is_active: boolean;
  role_bindings: LlmRole[];
  has_secret: boolean;
  masked_key: string;
  discovered_models: string[];
  created_at?: string;
  updated_at?: string;
}

export interface LlmProviderInput {
  name: string;
  preset_id: string;
  protocol: LlmProtocol;
  base_url: string;
  model: string;
  secret_mode: LlmSecretMode;
  api_key?: string;
  api_key_env?: string;
  allow_lan: boolean;
  is_active?: boolean;
  role_bindings: LlmRole[];
  discovered_models?: string[];
}

export interface LlmProvidersSnapshot {
  providers: LlmProvider[];
  active_provider_id: string | null;
  role_bindings: Record<string, string>;
}

export interface LlmDiscoverModelsRequest {
  provider_id?: string;
  preset_id?: string;
  protocol: LlmProtocol;
  base_url: string;
  secret_mode: LlmSecretMode;
  api_key?: string;
  api_key_env?: string;
  allow_lan: boolean;
}

export interface LlmDiscoverModelsResult {
  models: string[];
  source?: string;
  count?: number;
}

export interface LlmTestConnectionRequest {
  provider_id?: string;
  preset_id?: string;
  protocol: LlmProtocol;
  base_url: string;
  model: string;
  secret_mode: LlmSecretMode;
  api_key?: string;
  api_key_env?: string;
  allow_lan: boolean;
  check_json_mode?: boolean;
}

export interface LlmTestConnectionResult {
  ok: boolean;
  reachable: boolean;
  latency_ms: number | null;
  model: string;
  protocol: string;
  json_mode_ok: boolean | null;
  json_mode_detail?: string;
  message: string;
  error?: string;
  error_code?: string;
}

export const BUILTIN_LLM_PRESETS: LlmPreset[] = [
  {
    id: "deepseek",
    name: "DeepSeek",
    protocol: "openai_compatible",
    base_url: "https://api.deepseek.com/v1",
    default_model: "deepseek-chat",
    models: ["deepseek-chat", "deepseek-reasoner"],
    secret_mode: "keychain",
    default_env_var: "DEEPSEEK_API_KEY",
    allow_lan: false,
    description: "DeepSeek 官方 API，高性价比中文与代码推理",
  },
  {
    id: "openai",
    name: "OpenAI",
    protocol: "openai_compatible",
    base_url: "https://api.openai.com/v1",
    default_model: "gpt-4o-mini",
    models: ["gpt-4o-mini", "gpt-4o", "o3-mini"],
    secret_mode: "keychain",
    default_env_var: "OPENAI_API_KEY",
    allow_lan: false,
    description: "OpenAI 官方 Chat Completions 接口",
  },
  {
    id: "anthropic",
    name: "Anthropic Claude",
    protocol: "anthropic",
    base_url: "https://api.anthropic.com",
    default_model: "claude-3-7-sonnet-latest",
    models: ["claude-3-7-sonnet-latest", "claude-3-5-haiku-latest"],
    secret_mode: "keychain",
    default_env_var: "ANTHROPIC_API_KEY",
    allow_lan: false,
    description: "Anthropic /v1/messages 原生协议",
  },
  {
    id: "gemini",
    name: "Google Gemini",
    protocol: "gemini",
    base_url: "https://generativelanguage.googleapis.com/v1beta",
    default_model: "gemini-2.5-flash",
    models: ["gemini-2.5-flash", "gemini-2.5-pro"],
    secret_mode: "keychain",
    default_env_var: "GEMINI_API_KEY",
    allow_lan: false,
    description: "Google Gemini generateContent 接口",
  },
  {
    id: "qwen",
    name: "Qwen",
    protocol: "openai_compatible",
    base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    default_model: "qwen-plus",
    models: ["qwen-plus", "qwen-max", "qwen-turbo"],
    secret_mode: "keychain",
    default_env_var: "DASHSCOPE_API_KEY",
    allow_lan: false,
    description: "阿里云通义千问 DashScope 兼容接口",
  },
  {
    id: "siliconflow",
    name: "SiliconFlow",
    protocol: "openai_compatible",
    base_url: "https://api.siliconflow.cn/v1",
    default_model: "Qwen/Qwen2.5-72B-Instruct",
    models: ["Qwen/Qwen2.5-72B-Instruct", "deepseek-ai/DeepSeek-V3"],
    secret_mode: "keychain",
    default_env_var: "SILICONFLOW_API_KEY",
    allow_lan: false,
    description: "硅基流动聚合推理网关",
  },
  {
    id: "ollama",
    name: "Ollama (keyless)",
    protocol: "ollama",
    base_url: "http://127.0.0.1:11434",
    default_model: "qwen2.5:14b",
    models: ["qwen2.5:14b", "deepseek-r1:14b", "llama3.1:8b"],
    secret_mode: "none",
    default_env_var: "",
    allow_lan: false,
    description: "本机 Ollama 服务（无需 API Key）",
  },
  {
    id: "vllm",
    name: "vLLM/LM Studio",
    protocol: "openai_compatible",
    base_url: "http://127.0.0.1:1234/v1",
    default_model: "local-model",
    models: [],
    secret_mode: "none",
    default_env_var: "",
    allow_lan: false,
    description: "本机或内网 vLLM / LM Studio 服务",
  },
  {
    id: "custom_openai",
    name: "Custom OpenAI Compatible",
    protocol: "openai_compatible",
    base_url: "https://api.openai.com/v1",
    default_model: "gpt-4o-mini",
    models: [],
    secret_mode: "keychain",
    default_env_var: "PLC_LLM_API_KEY",
    allow_lan: false,
    description: "自定义兼容 OpenAI /v1/chat/completions 的网关",
  },
];

const VALID_ROLES = new Set<LlmRole>(["default", "fast", "reasoning"]);

function normalizeProtocol(raw: unknown): LlmProtocol {
  if (raw === "anthropic" || raw === "gemini" || raw === "ollama" || raw === "openai_compatible") {
    return raw;
  }
  return "openai_compatible";
}

function normalizeSecretMode(raw: unknown): LlmSecretMode {
  if (raw === "keychain" || raw === "env_var" || raw === "none") {
    return raw;
  }
  return "keychain";
}

/**
 * Normalize `role_bindings` whether backend returns `string[]` (e.g. `["default", "fast"]`)
 * or a role-to-provider map (e.g. `{ default: "prov-1", fast: "prov-1" }`).
 */
export function normalizeRoleBindings(raw: unknown, providerId?: string): LlmRole[] {
  if (Array.isArray(raw)) {
    return Array.from(
      new Set(raw.filter((item): item is LlmRole => typeof item === "string" && VALID_ROLES.has(item as LlmRole))),
    );
  }
  if (raw && typeof raw === "object") {
    const out: LlmRole[] = [];
    for (const [role, target] of Object.entries(raw as Record<string, unknown>)) {
      if (!VALID_ROLES.has(role as LlmRole)) continue;
      if (target === true || (providerId && target === providerId)) {
        out.push(role as LlmRole);
      }
    }
    return out;
  }
  return [];
}

function normalizePreset(raw: Record<string, unknown>): LlmPreset {
  const id = String(raw.id ?? raw.preset_id ?? "").trim();
  const builtin = BUILTIN_LLM_PRESETS.find((item) => item.id === id);
  const modelsRaw = Array.isArray(raw.models)
    ? raw.models.filter((m): m is string => typeof m === "string" && Boolean(m.trim()))
    : builtin?.models ?? [];
  const defaultModel = String(raw.default_model ?? raw.model ?? builtin?.default_model ?? "").trim();
  return {
    id: id || "custom_openai",
    name: String(raw.name ?? builtin?.name ?? id ?? "Custom"),
    protocol: normalizeProtocol(raw.protocol ?? builtin?.protocol),
    base_url: String(raw.base_url ?? builtin?.base_url ?? ""),
    default_model: defaultModel,
    models: modelsRaw.length ? modelsRaw : defaultModel ? [defaultModel] : [],
    secret_mode: normalizeSecretMode(raw.secret_mode ?? builtin?.secret_mode),
    default_env_var: String(raw.default_env_var ?? raw.api_key_env ?? builtin?.default_env_var ?? ""),
    allow_lan: Boolean(raw.allow_lan ?? false),
    description: String(raw.description ?? builtin?.description ?? ""),
  };
}

function normalizeProvider(raw: Record<string, unknown>, globalRoleMap?: Record<string, string>): LlmProvider {
  const id = String(raw.id ?? "");
  const directRoles = normalizeRoleBindings(raw.role_bindings, id);
  const mapRoles = globalRoleMap ? normalizeRoleBindings(globalRoleMap, id) : [];
  const role_bindings = Array.from(new Set([...directRoles, ...mapRoles]));
  const discovered_models = Array.isArray(raw.discovered_models)
    ? raw.discovered_models.filter((m): m is string => typeof m === "string" && Boolean(m.trim()))
    : [];

  return {
    id,
    name: String(raw.name ?? ""),
    preset_id: String(raw.preset_id ?? "custom_openai"),
    protocol: normalizeProtocol(raw.protocol),
    base_url: String(raw.base_url ?? ""),
    model: String(raw.model ?? ""),
    secret_mode: normalizeSecretMode(raw.secret_mode),
    api_key_env: String(raw.api_key_env ?? ""),
    allow_lan: Boolean(raw.allow_lan ?? false),
    is_active: Boolean(raw.is_active ?? false),
    role_bindings,
    has_secret: Boolean(raw.has_secret ?? false),
    masked_key: String(raw.masked_key ?? ""),
    discovered_models,
    created_at: typeof raw.created_at === "string" ? raw.created_at : undefined,
    updated_at: typeof raw.updated_at === "string" ? raw.updated_at : undefined,
  };
}

export function formatLlmError(err: unknown): string {
  if (err instanceof GatewayError) {
    return err.message;
  }
  return err instanceof Error ? err.message : String(err || "请求失败");
}

export function formatKeyStatusLabel(
  provider: Pick<LlmProvider, "secret_mode" | "has_secret" | "masked_key" | "api_key_env">,
): string {
  if (provider.secret_mode === "none") return "免密钥 (Keyless)";
  if (provider.secret_mode === "env_var") {
    return provider.api_key_env ? `Env: ${provider.api_key_env}` : "环境变量";
  }
  if (provider.masked_key) return provider.masked_key;
  if (provider.has_secret) return "Keychain 已保存";
  return "未设置密钥";
}

export async function fetchLlmPresets(): Promise<LlmPreset[]> {
  const data = await requestPlc<unknown>(`${LLM_API}/presets`);
  const list = Array.isArray(data)
    ? data
    : Array.isArray((data as { presets?: unknown[] } | null)?.presets)
      ? (data as { presets: unknown[] }).presets
      : [];
  const normalized = list
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(normalizePreset);
  return normalized.length ? normalized : BUILTIN_LLM_PRESETS;
}

export async function fetchLlmProvidersSnapshot(): Promise<LlmProvidersSnapshot> {
  const data = await requestPlc<unknown>(`${LLM_API}/providers`);
  const obj = (data && typeof data === "object" ? data : {}) as Record<string, unknown>;
  const globalRoleMap =
    obj.role_bindings && typeof obj.role_bindings === "object" && !Array.isArray(obj.role_bindings)
      ? (obj.role_bindings as Record<string, string>)
      : undefined;
  const rawList = Array.isArray(data)
    ? data
    : Array.isArray(obj.providers)
      ? obj.providers
      : [];
  const providers = rawList
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map((item) => normalizeProvider(item, globalRoleMap));
  const active_provider_id =
    typeof obj.active_provider_id === "string"
      ? obj.active_provider_id
      : providers.find((p) => p.is_active)?.id ?? null;

  return {
    providers: providers.map((p) =>
      active_provider_id && p.id === active_provider_id ? { ...p, is_active: true } : p,
    ),
    active_provider_id,
    role_bindings: globalRoleMap ?? {},
  };
}

export async function listLlmProviders(): Promise<LlmProvider[]> {
  const snap = await fetchLlmProvidersSnapshot();
  return snap.providers;
}

export async function createLlmProvider(payload: LlmProviderInput): Promise<LlmProvider> {
  const data = await requestPlc<Record<string, unknown>>(`${LLM_API}/providers`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const raw = (data?.provider && typeof data.provider === "object" ? data.provider : data) as Record<
    string,
    unknown
  >;
  return normalizeProvider(raw);
}

export async function updateLlmProvider(providerId: string, payload: Partial<LlmProviderInput>): Promise<LlmProvider> {
  const data = await requestPlc<Record<string, unknown>>(
    `${LLM_API}/providers/${encodeURIComponent(providerId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  const raw = (data?.provider && typeof data.provider === "object" ? data.provider : data) as Record<
    string,
    unknown
  >;
  return normalizeProvider(raw);
}

export async function deleteLlmProvider(providerId: string): Promise<{ deleted: string }> {
  const data = await requestPlc<Record<string, unknown>>(
    `${LLM_API}/providers/${encodeURIComponent(providerId)}`,
    { method: "DELETE" },
  );
  return { deleted: String(data?.deleted ?? providerId) };
}

export async function activateLlmProvider(
  providerId: string,
  roleBindings?: LlmRole[],
): Promise<LlmProvider> {
  const body = roleBindings ? { role_bindings: roleBindings } : {};
  const data = await requestPlc<Record<string, unknown>>(
    `${LLM_API}/providers/${encodeURIComponent(providerId)}/activate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  );
  const raw = (data?.provider && typeof data.provider === "object" ? data.provider : data) as Record<
    string,
    unknown
  >;
  return normalizeProvider(raw);
}

export async function discoverLlmModels(
  payload: LlmDiscoverModelsRequest,
): Promise<LlmDiscoverModelsResult> {
  const data = await requestPlc<Record<string, unknown>>(`${LLM_API}/providers/discover-models`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const models = Array.isArray(data?.models)
    ? data.models.filter((m): m is string => typeof m === "string" && Boolean(m.trim()))
    : [];
  return {
    models,
    source: typeof data?.source === "string" ? data.source : undefined,
    count: typeof data?.count === "number" ? data.count : models.length,
  };
}

export async function testLlmProvider(
  payload: LlmTestConnectionRequest,
): Promise<LlmTestConnectionResult> {
  const data = await requestPlc<Record<string, unknown>>(`${LLM_API}/providers/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ check_json_mode: true, ...payload }),
  });
  const ok = Boolean(data?.ok ?? data?.reachable ?? true);
  return {
    ok,
    reachable: Boolean(data?.reachable ?? ok),
    latency_ms: typeof data?.latency_ms === "number" ? data.latency_ms : null,
    model: String(data?.model ?? payload.model ?? ""),
    protocol: String(data?.protocol ?? payload.protocol ?? ""),
    json_mode_ok: typeof data?.json_mode_ok === "boolean" ? data.json_mode_ok : null,
    json_mode_detail: typeof data?.json_mode_detail === "string" ? data.json_mode_detail : undefined,
    message: String(data?.message ?? (ok ? "连接成功" : "连接失败")),
    error: typeof data?.error === "string" ? data.error : undefined,
    error_code: typeof data?.error_code === "string" ? data.error_code : undefined,
  };
}
