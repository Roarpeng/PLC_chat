"""Multi-provider LLM configuration store, OS credential vault, SSRF guard, and model tools."""
from __future__ import annotations

import copy
import ctypes
import ipaddress
import json
import os
import re
import socket
import tempfile
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

from gateway.app.services.plc.file_lock import CrossProcessLock

PROTOCOLS: tuple[str, ...] = ("openai_compatible", "anthropic", "gemini", "ollama")
SECRET_MODES: tuple[str, ...] = ("keychain", "env_var", "none")
ROLES: tuple[str, ...] = ("default", "fast", "reasoning")

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_CRED_TARGET_PREFIX = "openControl:llm:"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_METADATA_HOSTNAMES = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
})
_ALWAYS_BLOCKED_NETS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("fe80::/10"),
)
_PRIVATE_LAN_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)

_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "deepseek",
        "preset_id": "deepseek",
        "name": "DeepSeek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "model": "deepseek-chat",
        "suggested_models": ["deepseek-chat", "deepseek-reasoner", "deepseek-flash"],
        "models": ["deepseek-chat", "deepseek-reasoner", "deepseek-flash"],
        "secret_mode": "keychain",
        "default_env_var": "DEEPSEEK_API_KEY",
        "allow_lan": False,
        "description": "DeepSeek 官方 API（OpenAI 兼容，支持 deepseek-chat / deepseek-reasoner）",
    },
    {
        "id": "openai",
        "preset_id": "openai",
        "name": "OpenAI",
        "protocol": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "model": "gpt-4o-mini",
        "suggested_models": ["gpt-4o-mini", "gpt-4o", "o3-mini"],
        "models": ["gpt-4o-mini", "gpt-4o", "o3-mini"],
        "secret_mode": "keychain",
        "default_env_var": "OPENAI_API_KEY",
        "allow_lan": False,
        "description": "OpenAI 官方 API（GPT-4o / o3 系列）",
    },
    {
        "id": "anthropic",
        "preset_id": "anthropic",
        "name": "Anthropic Claude",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "default_model": "claude-sonnet-4-20250514",
        "model": "claude-sonnet-4-20250514",
        "suggested_models": [
            "claude-sonnet-4-20250514",
            "claude-3-5-sonnet-latest",
            "claude-3-5-haiku-latest",
        ],
        "models": [
            "claude-sonnet-4-20250514",
            "claude-3-5-sonnet-latest",
            "claude-3-5-haiku-latest",
        ],
        "secret_mode": "keychain",
        "default_env_var": "ANTHROPIC_API_KEY",
        "allow_lan": False,
        "description": "Anthropic Claude Messages API（/v1/messages）",
    },
    {
        "id": "gemini",
        "preset_id": "gemini",
        "name": "Google Gemini",
        "protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-2.5-flash",
        "model": "gemini-2.5-flash",
        "suggested_models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "secret_mode": "keychain",
        "default_env_var": "GEMINI_API_KEY",
        "allow_lan": False,
        "description": "Google Gemini REST API（generateContent）",
    },
    {
        "id": "qwen",
        "preset_id": "qwen",
        "name": "Qwen / DashScope",
        "protocol": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "model": "qwen-plus",
        "suggested_models": ["qwen-plus", "qwen-turbo", "qwen-max", "qwq-32b"],
        "models": ["qwen-plus", "qwen-turbo", "qwen-max", "qwq-32b"],
        "secret_mode": "keychain",
        "default_env_var": "DASHSCOPE_API_KEY",
        "allow_lan": False,
        "description": "阿里云百炼 / 通义千问 DashScope OpenAI 兼容接口",
    },
    {
        "id": "siliconflow",
        "preset_id": "siliconflow",
        "name": "SiliconFlow",
        "protocol": "openai_compatible",
        "base_url": "https://api.siliconflow.cn/v1",
        "default_model": "Qwen/Qwen2.5-72B-Instruct",
        "model": "Qwen/Qwen2.5-72B-Instruct",
        "suggested_models": [
            "Qwen/Qwen2.5-72B-Instruct",
            "deepseek-ai/DeepSeek-V3",
            "deepseek-ai/DeepSeek-R1",
        ],
        "models": [
            "Qwen/Qwen2.5-72B-Instruct",
            "deepseek-ai/DeepSeek-V3",
            "deepseek-ai/DeepSeek-R1",
        ],
        "secret_mode": "keychain",
        "default_env_var": "SILICONFLOW_API_KEY",
        "allow_lan": False,
        "description": "硅基流动 SiliconFlow 托管推理服务",
    },
    {
        "id": "ollama",
        "preset_id": "ollama",
        "name": "Ollama (本地无密钥)",
        "protocol": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "default_model": "qwen2.5:14b",
        "model": "qwen2.5:14b",
        "suggested_models": ["qwen2.5:14b", "llama3.1:8b", "deepseek-r1:14b"],
        "models": ["qwen2.5:14b", "llama3.1:8b", "deepseek-r1:14b"],
        "secret_mode": "none",
        "default_env_var": "",
        "allow_lan": False,
        "description": "本地 Ollama 推理服务（默认无需 API Key）",
    },
    {
        "id": "vllm",
        "preset_id": "vllm",
        "name": "vLLM / LM Studio",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:1234/v1",
        "default_model": "local-model",
        "model": "local-model",
        "suggested_models": ["local-model"],
        "models": ["local-model"],
        "secret_mode": "none",
        "default_env_var": "",
        "allow_lan": False,
        "description": "本地或内网 vLLM / LM Studio OpenAI 兼容推理服务",
    },
    {
        "id": "custom_openai",
        "preset_id": "custom_openai",
        "name": "Custom OpenAI Compatible",
        "protocol": "openai_compatible",
        "base_url": "",
        "default_model": "",
        "model": "",
        "suggested_models": [],
        "models": [],
        "secret_mode": "keychain",
        "default_env_var": "PLC_LLM_API_KEY",
        "allow_lan": False,
        "description": "自定义 OpenAI 兼容 API 端点（如企业网关、OneAPI 等）",
    },
)
_PRESET_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in _PRESETS}


def list_presets() -> list[dict[str, Any]]:
    return [copy.deepcopy(p) for p in _PRESETS]


def get_config_dir() -> Path:
    raw = os.getenv("OPENCONTROL_CONFIG_DIR", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".opencontrol"


def providers_file() -> Path:
    return get_config_dir() / "llm_providers.json"


def secrets_file() -> Path:
    return get_config_dir() / "secrets.json"


def mask_api_key(secret: str | None) -> str:
    """Return a masked representation (`sk-****xxxx` or `****`), never plaintext."""
    text = (secret or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "****"
    if text.startswith("sk-"):
        return f"sk-****{text[-4:]}"
    return f"****{text[-4:]}"


def clean_llm_text(text: str, *, strip_fences: bool = True) -> str:
    """Strip `<think>...</think>` reasoning blocks and optional markdown ```json fences."""
    cleaned = _THINK_RE.sub("", text or "").strip()
    if strip_fences:
        match = _FENCE_RE.match(cleaned)
        if match:
            cleaned = match.group(1).strip()
    return cleaned


def _check_ip_address(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_lan: bool) -> None:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if ip_obj.is_unspecified:
        raise ValueError(f"出于 SSRF 安全策略，禁止使用未指定地址: {ip_obj}")
    if ip_obj.is_multicast:
        raise ValueError(f"出于 SSRF 安全策略，禁止使用组播地址: {ip_obj}")
    if any(ip_obj in net for net in _ALWAYS_BLOCKED_NETS):
        raise ValueError(f"出于 SSRF 安全策略，禁止访问元数据/链路本地地址: {ip_obj}")
    if ip_obj.is_loopback:
        return
    if ip_obj.is_reserved:
        raise ValueError(f"出于 SSRF 安全策略，禁止使用保留地址: {ip_obj}")

    is_private = ip_obj.is_private or any(ip_obj in net for net in _PRIVATE_LAN_NETS)
    if is_private and not allow_lan:
        raise ValueError(
            f"出于 SSRF 安全策略，默认禁止访问内网地址 {ip_obj}（如需接入局域网推理服务，请开启“允许局域网地址”）"
        )


def validate_provider_url(url: str, *, allow_lan: bool = False) -> str:
    """Validate provider base URL against scheme, embedded credentials, and SSRF IP ranges."""
    candidate = (url or "").strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        raise ValueError(f"LLM 端点地址非法（需 http(s)://host[:port]）：{candidate!r}")

    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"LLM 端点地址非法（仅允许 http/https）：{candidate!r}")
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise ValueError("LLM 端点地址禁止包含 user:pass@ 凭证")

    hostname = (parsed.hostname or "").strip()
    if not hostname:
        raise ValueError(f"LLM 端点地址缺少有效主机名：{candidate!r}")

    host_lower = hostname.lower().rstrip(".")
    if host_lower in _METADATA_HOSTNAMES:
        raise ValueError(f"出于 SSRF 安全策略，禁止访问云元数据主机：{hostname}")

    is_ip_literal = False
    try:
        ip_obj = ipaddress.ip_address(host_lower)
        is_ip_literal = True
    except ValueError:
        ip_obj = None

    if is_ip_literal and ip_obj is not None:
        _check_ip_address(ip_obj, allow_lan=allow_lan)
    else:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror:
            addr_infos = []
        if addr_infos:
            for info in addr_infos:
                sockaddr = info[4]
                if not sockaddr:
                    continue
                ip_str = str(sockaddr[0]).split("%", 1)[0]
                try:
                    resolved_ip = ipaddress.ip_address(ip_str)
                except ValueError:
                    continue
                _check_ip_address(resolved_ip, allow_lan=allow_lan)
        elif not allow_lan and host_lower != "localhost" and not host_lower.endswith(".localhost") and "." not in host_lower:
            raise ValueError(f"出于 SSRF 安全策略，默认禁止访问未开启局域网许可的内部主机名：{hostname}")

    return candidate.rstrip("/")


# ---------------- Atomic locked JSON helpers ----------------


def _atomic_write_json(path: Path, payload: Any, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with CrossProcessLock(path):
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if mode is not None:
                try:
                    os.chmod(tmp, mode)
                except OSError:
                    pass
            for attempt in range(5):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
            if mode is not None:
                try:
                    os.chmod(path, mode)
                except OSError:
                    pass
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def _read_json_unlocked(path: Path, default: Any) -> Any:
    if not path.is_file():
        return copy.deepcopy(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else copy.deepcopy(default)
    except (OSError, ValueError):
        return copy.deepcopy(default)


# ---------------- Credential Vault (Windows CredMan + 0o600 file fallback) ----------------


def _cred_target(provider_id: str) -> str:
    return f"{_CRED_TARGET_PREFIX}{provider_id}"


def _advapi32():
    if os.name != "nt":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    return getattr(windll, "advapi32", None)


def _use_file_secret_backend() -> bool:
    forced = os.getenv("OPENCONTROL_SECRET_BACKEND", "").strip().lower()
    if forced == "file":
        return True
    return _advapi32() is None


def _build_cred_structures():
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    return wintypes, _CREDENTIALW


def _credman_write(provider_id: str, secret: str) -> bool:
    adv = _advapi32()
    if adv is None:
        return False
    wintypes, _CREDENTIALW = _build_cred_structures()
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob) if blob else None
    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = _cred_target(provider_id)
    cred.Comment = "openControl LLM API Key"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = buf if buf is not None else ctypes.POINTER(ctypes.c_ubyte)()
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = "opencontrol"
    try:
        adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
        adv.CredWriteW.restype = wintypes.BOOL
        ok = adv.CredWriteW(ctypes.byref(cred), 0)
    except (AttributeError, OSError):
        return False
    return bool(ok)


def _credman_read(provider_id: str) -> tuple[bool, str | None]:
    """Return (credman_available, secret_or_none)."""
    adv = _advapi32()
    if adv is None:
        return False, None
    wintypes, _CREDENTIALW = _build_cred_structures()
    pcred = ctypes.POINTER(_CREDENTIALW)()
    try:
        adv.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
        ]
        adv.CredReadW.restype = wintypes.BOOL
        adv.CredFree.argtypes = [ctypes.c_void_p]
        adv.CredFree.restype = None
        ok = adv.CredReadW(_cred_target(provider_id), _CRED_TYPE_GENERIC, 0, ctypes.byref(pcred))
    except (AttributeError, OSError):
        return False, None

    if not ok:
        err = ctypes.GetLastError() if hasattr(ctypes, "GetLastError") else 0
        if err in (0, _ERROR_NOT_FOUND):
            return True, None
        return False, None

    try:
        size = int(pcred.contents.CredentialBlobSize)
        ptr = pcred.contents.CredentialBlob
        if size <= 0 or not ptr:
            return True, ""
        raw = ctypes.string_at(ptr, size)
        if len(raw) % 2 == 0:
            try:
                return True, raw.decode("utf-16-le")
            except UnicodeDecodeError:
                pass
        return True, raw.decode("utf-8", errors="replace")
    finally:
        if pcred:
            adv.CredFree(pcred)


def _credman_delete(provider_id: str) -> None:
    adv = _advapi32()
    if adv is None:
        return
    try:
        from ctypes import wintypes

        adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        adv.CredDeleteW.restype = wintypes.BOOL
        adv.CredDeleteW(_cred_target(provider_id), _CRED_TYPE_GENERIC, 0)
    except (AttributeError, OSError):
        pass


def _file_secret_read(provider_id: str) -> str | None:
    path = secrets_file()
    with CrossProcessLock(path):
        data = _read_json_unlocked(path, {"secrets": {}})
        secrets = data.get("secrets") if isinstance(data.get("secrets"), dict) else {}
        val = secrets.get(provider_id)
        return str(val) if isinstance(val, str) and val else None


def _file_secret_write(provider_id: str, secret: str) -> None:
    path = secrets_file()
    with CrossProcessLock(path):
        data = _read_json_unlocked(path, {"secrets": {}})
        secrets = dict(data.get("secrets") or {})
        if secret:
            secrets[provider_id] = secret
        else:
            secrets.pop(provider_id, None)
        _atomic_write_json(path, {"version": 1, "secrets": secrets}, mode=0o600)


def _file_secret_delete(provider_id: str) -> None:
    path = secrets_file()
    if not path.is_file():
        return
    with CrossProcessLock(path):
        data = _read_json_unlocked(path, {"secrets": {}})
        secrets = dict(data.get("secrets") or {})
        if provider_id in secrets:
            secrets.pop(provider_id, None)
            _atomic_write_json(path, {"version": 1, "secrets": secrets}, mode=0o600)


def store_secret(provider_id: str, secret: str) -> str:
    """Persist API key in Windows Credential Manager with automatic `0o600` file fallback."""
    clean = (secret or "").strip()
    if not clean:
        delete_secret(provider_id)
        return "none"
    if not _use_file_secret_backend() and _credman_write(provider_id, clean):
        _file_secret_delete(provider_id)
        return "keychain"
    _file_secret_write(provider_id, clean)
    return "file"


def get_secret(provider_id: str) -> str | None:
    if not _use_file_secret_backend():
        ok, val = _credman_read(provider_id)
        if ok and val is not None:
            return val
    return _file_secret_read(provider_id)


def delete_secret(provider_id: str) -> None:
    if os.name == "nt" and os.getenv("OPENCONTROL_SECRET_BACKEND", "").strip().lower() != "file":
        _credman_delete(provider_id)
    _file_secret_delete(provider_id)


# ---------------- Store Load / Save / Sanitization ----------------


def _default_store() -> dict[str, Any]:
    return {
        "version": 1,
        "active_provider_id": "",
        "role_bindings": {role: "" for role in ROLES},
        "providers": [],
    }


def _load_store() -> dict[str, Any]:
    path = providers_file()
    with CrossProcessLock(path):
        raw = _read_json_unlocked(path, _default_store())
        providers = [p for p in (raw.get("providers") or []) if isinstance(p, dict) and p.get("id")]
        bindings = {role: "" for role in ROLES}
        raw_bindings = raw.get("role_bindings")
        if isinstance(raw_bindings, dict):
            for role in ROLES:
                val = str(raw_bindings.get(role) or "").strip()
                if val:
                    bindings[role] = val
        active_id = str(raw.get("active_provider_id") or "").strip()
        valid_ids = {str(p["id"]) for p in providers}
        if active_id and active_id not in valid_ids:
            active_id = ""
        for role in ROLES:
            if bindings[role] and bindings[role] not in valid_ids:
                bindings[role] = ""
        if active_id and not bindings["default"]:
            bindings["default"] = active_id
        return {
            "version": 1,
            "active_provider_id": active_id,
            "role_bindings": bindings,
            "providers": providers,
        }


def _save_store(store: dict[str, Any]) -> None:
    # Defense in depth: ensure no plaintext api_key field is ever persisted in llm_providers.json
    clean_providers: list[dict[str, Any]] = []
    for p in store.get("providers") or []:
        if not isinstance(p, dict):
            continue
        item = {k: v for k, v in p.items() if k not in {"api_key", "secret", "masked_key", "has_secret"}}
        clean_providers.append(item)
    payload = {
        "version": 1,
        "active_provider_id": str(store.get("active_provider_id") or ""),
        "role_bindings": {role: str((store.get("role_bindings") or {}).get(role) or "") for role in ROLES},
        "providers": clean_providers,
    }
    _atomic_write_json(providers_file(), payload)


def _resolve_raw_secret(record: dict[str, Any]) -> str:
    mode = str(record.get("secret_mode") or "keychain")
    if mode == "none":
        return ""
    if mode == "env_var":
        env_name = str(record.get("api_key_env") or "").strip()
        return os.getenv(env_name, "").strip() if env_name else ""
    return (get_secret(str(record["id"])) or "").strip()


def _public_provider_view(record: dict[str, Any], store: dict[str, Any]) -> dict[str, Any]:
    pid = str(record["id"])
    raw_secret = _resolve_raw_secret(record)
    has_secret = bool(raw_secret)
    masked = mask_api_key(raw_secret) if has_secret else ""
    bindings = store.get("role_bindings") or {}
    bound_roles = [role for role in ROLES if bindings.get(role) == pid]
    return {
        "id": pid,
        "name": str(record.get("name") or pid),
        "preset_id": str(record.get("preset_id") or "custom_openai"),
        "protocol": str(record.get("protocol") or "openai_compatible"),
        "base_url": str(record.get("base_url") or ""),
        "model": str(record.get("model") or ""),
        "secret_mode": str(record.get("secret_mode") or "keychain"),
        "api_key_env": str(record.get("api_key_env") or ""),
        "allow_lan": bool(record.get("allow_lan", False)),
        "is_active": pid == str(store.get("active_provider_id") or ""),
        "role_bindings": bound_roles,
        "has_secret": has_secret,
        "masked_key": masked,
        "discovered_models": list(record.get("discovered_models") or []),
        "created_at": str(record.get("created_at") or ""),
        "updated_at": str(record.get("updated_at") or ""),
    }


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_role_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw] if raw in ROLES else []
    if isinstance(raw, (list, tuple, set)):
        return [str(r) for r in raw if str(r) in ROLES]
    if isinstance(raw, dict):
        return [str(k) for k, v in raw.items() if str(k) in ROLES and bool(v)]
    return []


def list_providers() -> dict[str, Any]:
    store = _load_store()
    return {
        "providers": [_public_provider_view(p, store) for p in store["providers"]],
        "active_provider_id": store["active_provider_id"],
        "role_bindings": dict(store["role_bindings"]),
    }


def get_provider(provider_id: str) -> dict[str, Any]:
    store = _load_store()
    rec = next((p for p in store["providers"] if p["id"] == provider_id), None)
    if rec is None:
        raise KeyError(f"找不到 LLM 提供商: {provider_id}")
    return _public_provider_view(rec, store)


def create_provider(payload: dict[str, Any]) -> dict[str, Any]:
    preset_id = str(payload.get("preset_id") or "custom_openai").strip() or "custom_openai"
    preset = _PRESET_MAP.get(preset_id, _PRESET_MAP["custom_openai"])

    name = str(payload.get("name") or preset["name"]).strip()[:120]
    if not name:
        raise ValueError("提供商名称不能为空")

    protocol = str(payload.get("protocol") or preset["protocol"]).strip()
    if protocol not in PROTOCOLS:
        raise ValueError(f"不支持的协议类型: {protocol}")

    secret_mode = str(payload.get("secret_mode") or preset["secret_mode"]).strip()
    if secret_mode not in SECRET_MODES:
        raise ValueError(f"不支持的密钥模式: {secret_mode}")

    allow_lan = bool(payload.get("allow_lan", preset.get("allow_lan", False)))
    raw_url = str(payload.get("base_url") if payload.get("base_url") is not None else preset["base_url"]).strip()
    base_url = validate_provider_url(raw_url, allow_lan=allow_lan)

    model = str(payload.get("model") if payload.get("model") is not None else preset["default_model"]).strip()
    api_key_env = str(payload.get("api_key_env") or "").strip()
    if secret_mode == "env_var":
        if not api_key_env:
            api_key_env = str(preset.get("default_env_var") or "")
        if not api_key_env or not _ENV_NAME_RE.fullmatch(api_key_env):
            raise ValueError("secret_mode='env_var' 需要有效的环境变量名（如 DEEPSEEK_API_KEY）")
    else:
        api_key_env = ""

    raw_id = str(payload.get("id") or "").strip()
    if raw_id:
        if not _ID_RE.fullmatch(raw_id):
            raise ValueError("provider id 格式非法")
        pid = raw_id
    else:
        slug = re.sub(r"[^a-z0-9_-]", "-", preset_id.lower()).strip("-") or "provider"
        pid = f"{slug}-{uuid.uuid4().hex[:8]}"

    with CrossProcessLock(providers_file()):
        store = _load_store()
        if any(p["id"] == pid for p in store["providers"]):
            raise ValueError(f"提供商 ID 已存在: {pid}")

        now = _now_iso()
        record: dict[str, Any] = {
            "id": pid,
            "name": name,
            "preset_id": preset_id,
            "protocol": protocol,
            "base_url": base_url,
            "model": model,
            "secret_mode": secret_mode,
            "api_key_env": api_key_env,
            "allow_lan": allow_lan,
            "discovered_models": list(payload.get("discovered_models") or []),
            "created_at": now,
            "updated_at": now,
        }

        api_key = str(payload.get("api_key") or "").strip()
        if secret_mode == "keychain" and api_key:
            store_secret(pid, api_key)

        store["providers"].append(record)

        roles = _normalize_role_list(payload.get("role_bindings"))
        if payload.get("is_active"):
            store["active_provider_id"] = pid
            if "default" not in roles:
                roles.append("default")
        for role in roles:
            store["role_bindings"][role] = pid
            if role == "default" and not store["active_provider_id"]:
                store["active_provider_id"] = pid

        _save_store(store)
        return _public_provider_view(record, store)


def update_provider(provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with CrossProcessLock(providers_file()):
        store = _load_store()
        idx = next((i for i, p in enumerate(store["providers"]) if p["id"] == provider_id), None)
        if idx is None:
            raise KeyError(f"找不到 LLM 提供商: {provider_id}")

        cur = dict(store["providers"][idx])
        if "name" in payload and payload["name"] is not None:
            name = str(payload["name"]).strip()[:120]
            if not name:
                raise ValueError("提供商名称不能为空")
            cur["name"] = name
        if "preset_id" in payload and payload["preset_id"] is not None:
            cur["preset_id"] = str(payload["preset_id"]).strip() or "custom_openai"
        if "protocol" in payload and payload["protocol"] is not None:
            proto = str(payload["protocol"]).strip()
            if proto not in PROTOCOLS:
                raise ValueError(f"不支持的协议类型: {proto}")
            cur["protocol"] = proto
        if "secret_mode" in payload and payload["secret_mode"] is not None:
            sm = str(payload["secret_mode"]).strip()
            if sm not in SECRET_MODES:
                raise ValueError(f"不支持的密钥模式: {sm}")
            cur["secret_mode"] = sm
        if "allow_lan" in payload and payload["allow_lan"] is not None:
            cur["allow_lan"] = bool(payload["allow_lan"])

        raw_url = str(payload["base_url"]).strip() if payload.get("base_url") is not None else cur["base_url"]
        cur["base_url"] = validate_provider_url(raw_url, allow_lan=bool(cur.get("allow_lan", False)))

        if "model" in payload and payload["model"] is not None:
            cur["model"] = str(payload["model"]).strip()

        if cur["secret_mode"] == "env_var":
            env_name = str(
                payload["api_key_env"] if payload.get("api_key_env") is not None else cur.get("api_key_env", "")
            ).strip()
            if not env_name or not _ENV_NAME_RE.fullmatch(env_name):
                raise ValueError("secret_mode='env_var' 需要有效的环境变量名")
            cur["api_key_env"] = env_name
            delete_secret(provider_id)
        elif cur["secret_mode"] == "none":
            cur["api_key_env"] = ""
            delete_secret(provider_id)
        else:
            cur["api_key_env"] = ""
            if payload.get("clear_secret"):
                delete_secret(provider_id)
            elif payload.get("api_key") is not None and str(payload["api_key"]).strip():
                store_secret(provider_id, str(payload["api_key"]).strip())

        if isinstance(payload.get("discovered_models"), list):
            cur["discovered_models"] = [str(m) for m in payload["discovered_models"] if str(m).strip()]

        cur["updated_at"] = _now_iso()
        store["providers"][idx] = cur

        if "role_bindings" in payload and payload["role_bindings"] is not None:
            roles = set(_normalize_role_list(payload["role_bindings"]))
            for role in ROLES:
                if role in roles:
                    store["role_bindings"][role] = provider_id
                elif store["role_bindings"].get(role) == provider_id:
                    store["role_bindings"][role] = ""

        if payload.get("is_active") is True:
            store["active_provider_id"] = provider_id
            store["role_bindings"]["default"] = provider_id
        elif payload.get("is_active") is False and store["active_provider_id"] == provider_id:
            store["active_provider_id"] = ""

        _save_store(store)
        return _public_provider_view(cur, store)


def delete_provider(provider_id: str) -> dict[str, Any]:
    with CrossProcessLock(providers_file()):
        store = _load_store()
        before = len(store["providers"])
        store["providers"] = [p for p in store["providers"] if p["id"] != provider_id]
        if len(store["providers"]) == before:
            raise KeyError(f"找不到 LLM 提供商: {provider_id}")
        if store["active_provider_id"] == provider_id:
            store["active_provider_id"] = ""
        for role in ROLES:
            if store["role_bindings"].get(role) == provider_id:
                store["role_bindings"][role] = ""
        delete_secret(provider_id)
        _save_store(store)
        return {"deleted": provider_id}


def activate_provider(
    provider_id: str,
    *,
    role: str | None = None,
    roles: list[str] | None = None,
    role_bindings: list[str] | dict[str, str] | None = None,
) -> dict[str, Any]:
    with CrossProcessLock(providers_file()):
        store = _load_store()
        valid_ids = {str(p["id"]) for p in store["providers"]}
        if provider_id not in valid_ids:
            raise KeyError(f"找不到 LLM 提供商: {provider_id}")

        if isinstance(role_bindings, dict):
            for r, target_pid in role_bindings.items():
                if r not in ROLES:
                    raise ValueError(f"不支持的模型角色: {r}")
                tpid = str(target_pid or "").strip()
                if tpid and tpid not in valid_ids:
                    raise KeyError(f"找不到 LLM 提供商: {tpid}")
                store["role_bindings"][r] = tpid
            if store["role_bindings"].get("default"):
                store["active_provider_id"] = store["role_bindings"]["default"]
            else:
                store["active_provider_id"] = provider_id
        else:
            target_roles: list[str] = []
            if role:
                if role not in ROLES:
                    raise ValueError(f"不支持的模型角色: {role}")
                target_roles.append(role)
            for r in roles or []:
                if r not in ROLES:
                    raise ValueError(f"不支持的模型角色: {r}")
                if r not in target_roles:
                    target_roles.append(r)
            if isinstance(role_bindings, list):
                for r in role_bindings:
                    if r not in ROLES:
                        raise ValueError(f"不支持的模型角色: {r}")
                    if r not in target_roles:
                        target_roles.append(r)

            if not target_roles:
                target_roles = ["default"]

            for r in target_roles:
                store["role_bindings"][r] = provider_id
            if "default" in target_roles or not store["active_provider_id"]:
                store["active_provider_id"] = provider_id

        _save_store(store)
        rec = next(p for p in store["providers"] if p["id"] == provider_id)
        return _public_provider_view(rec, store)


def get_role_bindings() -> dict[str, str]:
    return dict(_load_store()["role_bindings"])


def resolve_active_provider(role: str = "default") -> dict[str, Any] | None:
    """Resolve active or role-bound provider runtime settings (never returns plaintext in logs/status)."""
    store = _load_store()
    bindings = store.get("role_bindings") or {}
    candidate_id = str(bindings.get(role) or "").strip()
    if not candidate_id and role != "default":
        candidate_id = str(bindings.get("default") or "").strip()
    if not candidate_id:
        candidate_id = str(store.get("active_provider_id") or "").strip()
    if not candidate_id:
        return None

    rec = next((p for p in store["providers"] if p["id"] == candidate_id), None)
    if rec is None:
        return None

    base_url = validate_provider_url(
        str(rec.get("base_url") or ""),
        allow_lan=bool(rec.get("allow_lan", False)),
    )
    model = str(rec.get("model") or "").strip()
    if not model:
        return None

    secret_mode = str(rec.get("secret_mode") or "keychain")
    api_key = _resolve_raw_secret(rec)
    if secret_mode != "none" and not api_key:
        return None

    protocol = str(rec.get("protocol") or "openai_compatible")
    return {
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "protocol": protocol,
        "provider_type": protocol,
        "provider_id": str(rec["id"]),
        "preset_id": str(rec.get("preset_id") or "custom_openai"),
        "allow_lan": bool(rec.get("allow_lan", False)),
        "secret_mode": secret_mode,
        "has_secret": bool(api_key),
        "masked_key": mask_api_key(api_key) if api_key else "",
        "role_bindings": dict(bindings),
    }


def _resolve_inline_or_saved(payload: dict[str, Any]) -> dict[str, Any]:
    pid = str(payload.get("provider_id") or "").strip()
    saved: dict[str, Any] | None = None
    if pid:
        store = _load_store()
        saved = next((p for p in store["providers"] if p["id"] == pid), None)
        if saved is None:
            raise KeyError(f"找不到 LLM 提供商: {pid}")

    preset_id = str(
        payload.get("preset_id") or (saved or {}).get("preset_id") or "custom_openai"
    ).strip()
    preset = _PRESET_MAP.get(preset_id, _PRESET_MAP["custom_openai"])

    protocol = str(
        payload.get("protocol") or (saved or {}).get("protocol") or preset["protocol"]
    ).strip()
    if protocol not in PROTOCOLS:
        raise ValueError(f"不支持的协议类型: {protocol}")

    allow_lan = bool(
        payload["allow_lan"]
        if payload.get("allow_lan") is not None
        else (saved or {}).get("allow_lan", preset.get("allow_lan", False))
    )
    raw_url = str(
        payload["base_url"]
        if payload.get("base_url") is not None
        else (saved or {}).get("base_url") or preset["base_url"]
    ).strip()
    base_url = validate_provider_url(raw_url, allow_lan=allow_lan)

    model = str(
        payload["model"]
        if payload.get("model") is not None
        else (saved or {}).get("model") or preset["default_model"]
    ).strip()

    secret_mode = str(
        payload.get("secret_mode") or (saved or {}).get("secret_mode") or preset["secret_mode"]
    ).strip()
    if secret_mode not in SECRET_MODES:
        raise ValueError(f"不支持的密钥模式: {secret_mode}")

    api_key = ""
    if secret_mode != "none":
        inline_key = str(payload.get("api_key") or "").strip()
        if inline_key:
            api_key = inline_key
        elif secret_mode == "env_var":
            env_name = str(
                payload.get("api_key_env") or (saved or {}).get("api_key_env") or ""
            ).strip()
            api_key = os.getenv(env_name, "").strip() if env_name else ""
        elif saved is not None:
            api_key = _resolve_raw_secret(saved)

    return {
        "provider_id": pid,
        "preset_id": preset_id,
        "protocol": protocol,
        "provider_type": protocol,
        "base_url": base_url,
        "model": model,
        "secret_mode": secret_mode,
        "api_key": api_key,
        "allow_lan": allow_lan,
    }


def _httpx_client(timeout_s: float, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": False}
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(**kwargs)


def discover_models(
    payload: dict[str, Any],
    *,
    timeout_s: float = 15.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Discover available models from provider API using `httpx` with `follow_redirects=False`."""
    cfg = _resolve_inline_or_saved(payload)
    protocol = cfg["protocol"]
    base_url = cfg["base_url"].rstrip("/")
    api_key = cfg["api_key"]

    headers: dict[str, str] = {"Accept": "application/json"}
    if protocol == "anthropic":
        url = f"{base_url}/messages" if base_url.endswith("/v1") else f"{base_url}/v1/messages"
        url = url[:-len("/messages")] + "/models"
        if api_key:
            headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif protocol == "gemini":
        url = f"{base_url}/models" if "/v1" in base_url else f"{base_url}/v1beta/models"
        if api_key:
            headers["x-goog-api-key"] = api_key
    elif protocol == "ollama":
        root = re.sub(r"/v1/?$", "", base_url)
        url = f"{root}/api/tags"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    else:
        url = f"{base_url}/models"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

    models: list[str] = []
    source = "remote"
    with _httpx_client(timeout_s, transport=transport) as client:
        resp = client.get(url, headers=headers)
        if 300 <= resp.status_code < 400:
            raise RuntimeError(f"LLM 请求禁止 HTTP 重定向（HTTP {resp.status_code}）")
        if len(resp.content) > _MAX_RESPONSE_BYTES:
            raise RuntimeError(f"LLM 响应体超过上限（{_MAX_RESPONSE_BYTES} 字节）")
        if resp.status_code in {404, 405} and protocol == "anthropic":
            preset = _PRESET_MAP.get(cfg["preset_id"], _PRESET_MAP["anthropic"])
            models = list(preset.get("suggested_models") or [])
            source = "curated_fallback"
        elif resp.status_code >= 400:
            detail = resp.text[:300]
            raise RuntimeError(f"模型列表拉取失败（HTTP {resp.status_code}）：{detail}")
        else:
            try:
                body = resp.json()
            except ValueError as exc:
                raise RuntimeError("模型列表响应不是合法 JSON") from exc
            if protocol == "ollama":
                for item in body.get("models") or []:
                    if isinstance(item, dict):
                        name = str(item.get("name") or item.get("model") or "").strip()
                        if name and name not in models:
                            models.append(name)
            elif protocol == "gemini":
                for item in body.get("models") or []:
                    if isinstance(item, dict):
                        raw_name = str(item.get("name") or "").strip()
                        name = raw_name.removeprefix("models/")
                        if name and name not in models:
                            models.append(name)
            else:
                items = body.get("data") if isinstance(body, dict) else None
                if not isinstance(items, list) and isinstance(body, dict):
                    items = body.get("models")
                for item in items or []:
                    if isinstance(item, dict) and item.get("id"):
                        name = str(item["id"]).strip()
                        if name and name not in models:
                            models.append(name)
                    elif isinstance(item, str) and item.strip():
                        name = item.strip()
                        if name not in models:
                            models.append(name)

    pid = cfg["provider_id"]
    if pid and models:
        with CrossProcessLock(providers_file()):
            store = _load_store()
            for p in store["providers"]:
                if p["id"] == pid:
                    p["discovered_models"] = models
                    p["updated_at"] = _now_iso()
                    _save_store(store)
                    break

    return {"models": models, "provider_id": pid, "source": source}


def test_provider_connection(
    payload: dict[str, Any],
    *,
    timeout_s: float = 20.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Send a minimal JSON-mode probe to verify connectivity, auth, and structured JSON output."""
    from gateway.app.services.plc import llm_explain

    cfg = _resolve_inline_or_saved(payload)
    if not cfg["model"]:
        raise ValueError("请先填写或选择模型名称后再测试连接")
    if cfg["secret_mode"] != "none" and not cfg["api_key"]:
        raise ValueError("当前认证模式需要提供 API Key（或先在环境变量中配置）")

    messages = [
        {"role": "system", "content": 'You are a connectivity check. Reply ONLY with JSON: {"pong": true}.'},
        {"role": "user", "content": "ping"},
    ]
    t0 = time.perf_counter()
    try:
        text, _usage = llm_explain.chat_completion_raw(
            messages,
            cfg,
            timeout_s=timeout_s,
            max_tokens=64,
            json_mode=True,
            transport=transport,
            _force_httpx=True,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        cleaned = clean_llm_text(text, strip_fences=True)
        json_ok = False
        try:
            parsed = json.loads(cleaned)
            json_ok = isinstance(parsed, dict)
        except json.JSONDecodeError:
            json_ok = False
        return {
            "ok": True,
            "reachable": True,
            "connected": True,
            "json_mode_ok": json_ok,
            "json_mode_detail": "结构化 JSON 输出校验通过" if json_ok else "端点已连通，但返回非严格 JSON 对象",
            "latency_ms": latency_ms,
            "model": cfg["model"],
            "protocol": cfg["protocol"],
            "sample_reply": cleaned[:160],
            "message": f"连接成功（{latency_ms} ms）",
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        err_msg = str(exc)[:300]
        return {
            "ok": False,
            "reachable": False,
            "connected": False,
            "json_mode_ok": False,
            "json_mode_detail": err_msg,
            "latency_ms": latency_ms,
            "model": cfg["model"],
            "protocol": cfg["protocol"],
            "sample_reply": "",
            "message": f"连接失败：{err_msg}",
            "error": err_msg,
        }
