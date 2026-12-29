"""LLM 深度解释与多协议适配：把块的规则引擎结构化分析作为脚手架，交由多协议 LLM 端点生成工程师向解释。

配置优先级：
1. RESEARCHOS_DISABLE_LLM=1/true/yes/on -> 返回 None（单元测试或离线强制关闭）。
2. 显式环境变量（进程环境或 Windows 注册表持久变量）：PLC_LLM_BASE_URL + PLC_LLM_API_KEY + PLC_LLM_MODEL。
3. ~/.opencontrol/llm_providers.json（或 OPENCONTROL_CONFIG_DIR）中激活/按角色绑定的提供商配置。
4. DEEPSEEK_API_KEY 回退（缺省端点 https://api.deepseek.com/v1 + deepseek-flash）。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import httpx

from gateway.app.services.plc import llm_providers

_DEEPSEEK_DEFAULT_BASE = "https://api.deepseek.com/v1"
# DeepSeek 现行低价型号（官方文档模型名；deepseek-chat 为旧别名仍可用）
_DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"
# V4 系列 thinking 默认开启会额外产出 reasoning tokens；问答/解释/ops 类任务
# 不需要，显式关闭省钱（仅对 deepseek 端点发送，避免污染其他兼容端点）。
_THINKING_OFF = {"type": "disabled"}
_THINKING_ON = {"type": "enabled"}
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用出网 HTTP 重定向，防御 SSRF 绕过（CWE-918）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise RuntimeError(f"LLM 请求禁止 HTTP 重定向（HTTP {code}）")


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


class LlmNotConfigured(RuntimeError):
    """缺少可用 LLM 配置。"""


class _ThinkStreamFilter:
    """Incrementally strip `<think>...</think>` blocks from streamed content deltas."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        out: list[str] = []
        while self._buf:
            lower = self._buf.lower()
            if self._in_think:
                close_idx = lower.find(self._CLOSE)
                if close_idx >= 0:
                    self._buf = self._buf[close_idx + len(self._CLOSE) :]
                    self._in_think = False
                    continue
                keep = len(self._CLOSE) - 1
                if len(self._buf) > keep:
                    self._buf = self._buf[-keep:]
                break
            open_idx = lower.find(self._OPEN)
            if open_idx >= 0:
                if open_idx > 0:
                    out.append(self._buf[:open_idx])
                self._buf = self._buf[open_idx + len(self._OPEN) :]
                self._in_think = True
                continue
            # Hold back any trailing partial prefix of "<think>"
            hold = 0
            max_check = min(len(self._buf), len(self._OPEN) - 1)
            for size in range(max_check, 0, -1):
                if self._OPEN.startswith(lower[-size:]):
                    hold = size
                    break
            if hold:
                if len(self._buf) > hold:
                    out.append(self._buf[:-hold])
                    self._buf = self._buf[-hold:]
            else:
                out.append(self._buf)
                self._buf = ""
            break
        return "".join(out)

    def flush(self) -> str:
        if self._in_think:
            self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        return rem


def _registry_env_value(name: str) -> str:
    """读 Windows 持久环境变量（setx 写入的 User/Machine 注册表作用域）。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    for root, path in (
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    ):
        try:
            with winreg.OpenKey(root, path) as key:
                value, _type = winreg.QueryValueEx(key, name)
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _resolve_deepseek_key() -> str:
    return os.getenv("DEEPSEEK_API_KEY", "").strip() or _registry_env_value("DEEPSEEK_API_KEY")


def _validated_base_url(base: str, *, allow_lan: bool = True) -> str:
    """校验 LLM 兼容端点根地址，防御配置异常导致的 SSRF（CWE-918）。"""
    candidate = (base or "").strip()
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError(f"LLM 端点地址非法（需 http(s)://host[:port]）：{candidate!r}")
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise RuntimeError("LLM 端点地址禁止包含 user:pass@ 凭证")
    if not parsed.hostname:
        raise RuntimeError(f"LLM 端点地址缺少有效主机名：{candidate!r}")
    try:
        return llm_providers.validate_provider_url(candidate, allow_lan=allow_lan)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def llm_settings(*, ignore_disable: bool = False, role: str = "default") -> dict[str, Any] | None:
    if not ignore_disable and os.getenv("RESEARCHOS_DISABLE_LLM", "").strip().lower() in {"1", "true", "yes", "on"}:
        return None

    def _env_or_registry(name: str) -> str:
        return os.getenv(name, "").strip() or _registry_env_value(name)

    base = _env_or_registry("PLC_LLM_BASE_URL").rstrip("/")
    key = _env_or_registry("PLC_LLM_API_KEY")
    model = _env_or_registry("PLC_LLM_MODEL")

    if base and key and model:
        return {
            "base_url": _validated_base_url(base, allow_lan=True),
            "api_key": key,
            "model": model,
            "protocol": "openai_compatible",
            "provider_type": "openai_compatible",
            "provider_id": "",
            "preset_id": "",
            "has_secret": True,
            "masked_key": llm_providers.mask_api_key(key),
        }

    provider_cfg = llm_providers.resolve_active_provider(role=role)
    if provider_cfg is not None:
        return provider_cfg

    if not key:
        deepseek_key = _resolve_deepseek_key()
        if deepseek_key:
            key = deepseek_key
            base = base or _DEEPSEEK_DEFAULT_BASE
            model = model or _DEEPSEEK_DEFAULT_MODEL

    if not (base and key and model):
        return None
    return {
        "base_url": _validated_base_url(base, allow_lan=True),
        "api_key": key,
        "model": model,
        "protocol": "openai_compatible",
        "provider_type": "openai_compatible",
        "provider_id": "",
        "preset_id": "deepseek" if "deepseek" in base.lower() else "",
        "has_secret": True,
        "masked_key": llm_providers.mask_api_key(key),
    }


def build_explain_prompt(block: dict[str, Any], scaffold: dict[str, Any]) -> list[dict[str, str]]:
    """结构化提示词：系统角色 + 块数据 + 规则引擎预分析（脚手架）。"""
    system = (
        "你是一位资深西门子 PLC 工业自动化工程师。根据给定的块数据与初步分析，"
        "用中文写一段面向同行的深度解释：该块的工艺用途、控制策略（自锁/互锁/时序等）、"
        "信号语义、与其他块的协作关系、潜在风险或改进建议。"
        "直接输出正文（可分 3-5 个短段，可用「」强调信号名），不要开场白、不要复述数据。"
    )
    user = json.dumps(
        {
            "block": {
                "name": block.get("name"),
                "type": block.get("block_type"),
                "language": block.get("language"),
                "comment": block.get("comment", ""),
                "interface": block.get("interface", []),
                "networks": [
                    {"id": n.get("id"), "title": n.get("title", ""), "scl": n.get("scl_text", "")}
                    for n in block.get("networks", [])
                ],
            },
            "初步分析（规则引擎，供参考）：": scaffold,
        },
        ensure_ascii=False,
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _is_deepseek_endpoint(settings: dict[str, Any]) -> bool:
    base = str(settings.get("base_url") or "").lower()
    model = str(settings.get("model") or "").lower()
    return "deepseek.com" in base or model.startswith("deepseek")


def _provider_protocol(settings: dict[str, Any]) -> str:
    proto = str(settings.get("protocol") or settings.get("provider_type") or "openai_compatible").strip()
    return proto if proto in llm_providers.PROTOCOLS else "openai_compatible"


def _split_system_messages(messages: list[dict[str, str]]) -> tuple[str, list[dict[str, str]]]:
    sys_parts: list[str] = []
    chat_msgs: list[dict[str, str]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "")
        if role == "system":
            if content.strip():
                sys_parts.append(content)
        else:
            chat_msgs.append({"role": role, "content": content})
    return "\n\n".join(sys_parts), chat_msgs


def _build_protocol_request(
    protocol: str,
    messages: list[dict[str, str]],
    settings: dict[str, Any],
    *,
    max_tokens: int | None,
    json_mode: bool,
    think: bool,
    stream: bool,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    base = str(settings["base_url"]).rstrip("/")
    api_key = str(settings.get("api_key") or "")
    model = str(settings["model"])

    if protocol == "anthropic":
        url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        sys_text, chat_msgs = _split_system_messages(messages)
        if json_mode:
            hint = "请仅输出合法 JSON 对象，不要包含 Markdown 代码块或额外解释。"
            sys_text = f"{sys_text}\n\n{hint}".strip() if sys_text else hint
        payload: dict[str, Any] = {
            "model": model,
            "messages": chat_msgs or [{"role": "user", "content": ""}],
            "max_tokens": max_tokens or 2048,
            "temperature": 0.3,
            "stream": stream,
        }
        if sys_text:
            payload["system"] = sys_text
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        return url, headers, payload

    if protocol == "gemini":
        prefix = base if "/v1" in base else f"{base}/v1beta"
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        url = f"{prefix}/models/{model}:{action}"
        sys_text, chat_msgs = _split_system_messages(messages)
        gen_cfg: dict[str, Any] = {"temperature": 0.3}
        if max_tokens:
            gen_cfg["maxOutputTokens"] = max_tokens
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "contents": [
                {
                    "role": "model" if m["role"] == "assistant" else "user",
                    "parts": [{"text": m["content"]}],
                }
                for m in (chat_msgs or [{"role": "user", "content": ""}])
            ],
            "generationConfig": gen_cfg,
        }
        if sys_text:
            payload["system_instruction"] = {"parts": [{"text": sys_text}]}
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["x-goog-api-key"] = api_key
        return url, headers, payload

    if protocol == "ollama":
        root = re.sub(r"/v1/?$", "", base)
        url = f"{root}/api/chat"
        options: dict[str, Any] = {"temperature": 0.3}
        if max_tokens:
            options["num_predict"] = max_tokens
        payload = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "options": options,
        }
        if json_mode:
            payload["format"] = "json"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return url, headers, payload

    # openai_compatible (default)
    url = f"{base}/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.3,
        "stream": stream,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    if json_mode and not stream:
        payload["response_format"] = {"type": "json_object"}
    if _is_deepseek_endpoint(settings):
        payload["thinking"] = _THINKING_ON if think else _THINKING_OFF
        if stream:
            payload["stream_options"] = {"include_usage": True}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return url, headers, payload


def _parse_protocol_response(protocol: str, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if protocol == "anthropic":
        blocks = body.get("content")
        if not isinstance(blocks, list):
            raise RuntimeError(f"Anthropic 响应格式异常：{json.dumps(body, ensure_ascii=False)[:300]}")
        parts = [
            str(b.get("text") or "")
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        raw_usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        usage = {
            **raw_usage,
            "prompt_tokens": raw_usage.get("input_tokens", 0),
            "completion_tokens": raw_usage.get("output_tokens", 0),
        }
        return llm_providers.clean_llm_text("".join(parts), strip_fences=True), usage

    if protocol == "gemini":
        try:
            parts = body["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Gemini 响应格式异常：{json.dumps(body, ensure_ascii=False)[:300]}") from exc
        texts = [
            str(p.get("text") or "")
            for p in parts
            if isinstance(p, dict) and not p.get("thought") and "text" in p
        ]
        meta = body.get("usageMetadata") if isinstance(body.get("usageMetadata"), dict) else {}
        usage = {
            **meta,
            "prompt_tokens": meta.get("promptTokenCount", 0),
            "completion_tokens": meta.get("candidatesTokenCount", 0),
            "total_tokens": meta.get("totalTokenCount", 0),
        }
        return llm_providers.clean_llm_text("".join(texts), strip_fences=True), usage

    if protocol == "ollama":
        msg = body.get("message")
        if not isinstance(msg, dict) or "content" not in msg:
            raise RuntimeError(f"Ollama 响应格式异常：{json.dumps(body, ensure_ascii=False)[:300]}")
        raw_content = msg.get("content")
        if raw_content is None:
            text = ""
        elif isinstance(raw_content, str):
            text = llm_providers.clean_llm_text(raw_content, strip_fences=True)
        else:
            raise RuntimeError(f"Ollama 响应 content 类型异常：{type(raw_content).__name__}")
        usage = {
            "prompt_tokens": body.get("prompt_eval_count", 0),
            "completion_tokens": body.get("eval_count", 0),
        }
        return text, usage

    # openai_compatible
    try:
        raw_content = body["choices"][0]["message"].get("content")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise RuntimeError(f"LLM 响应格式异常：{json.dumps(body, ensure_ascii=False)[:300]}") from exc
    if raw_content is None:
        text = ""
    elif isinstance(raw_content, str):
        text = llm_providers.clean_llm_text(raw_content, strip_fences=True)
    else:
        raise RuntimeError(f"LLM 响应 content 类型异常：{type(raw_content).__name__}")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return text, usage


def _httpx_post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    *,
    timeout_s: float,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.post(url, headers=headers, json=payload)
    except httpx.RequestError as exc:
        raise RuntimeError(f"LLM 端点不可达：{exc}") from exc

    if 300 <= resp.status_code < 400:
        raise RuntimeError(f"LLM 请求禁止 HTTP 重定向（HTTP {resp.status_code}）")
    if len(resp.content) > _MAX_RESPONSE_BYTES:
        raise RuntimeError(f"LLM 响应体超过上限（{_MAX_RESPONSE_BYTES} 字节）")
    if resp.status_code >= 400:
        detail = resp.text[:300]
        raise RuntimeError(f"LLM 端点返回 HTTP {resp.status_code}：{detail}")
    return resp.json()


def chat_completion_raw(
    messages: list[dict[str, str]],
    settings: dict[str, Any],
    *,
    timeout_s: float = 60.0,
    max_tokens: int | None = None,
    json_mode: bool = False,
    think: bool = False,
    transport: httpx.BaseTransport | None = None,
    _force_httpx: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Send chat completion across openai_compatible / anthropic / gemini / ollama protocols."""
    protocol = _provider_protocol(settings)
    url, headers, payload = _build_protocol_request(
        protocol,
        messages,
        settings,
        max_tokens=max_tokens,
        json_mode=json_mode,
        think=think,
        stream=False,
    )

    if protocol == "openai_compatible" and transport is None and not _force_httpx:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=timeout_s) as resp:
                raw_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw_bytes) > _MAX_RESPONSE_BYTES:
                    raise RuntimeError(f"LLM 响应体超过上限（{_MAX_RESPONSE_BYTES} 字节）")
                body = json.loads(raw_bytes.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"LLM 端点返回 HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM 端点不可达：{exc.reason}") from exc
    else:
        body = _httpx_post_json(url, headers, payload, timeout_s=timeout_s, transport=transport)

    return _parse_protocol_response(protocol, body)


def call_chat_completions(
    messages: list[dict[str, str]],
    settings: dict[str, Any],
    timeout_s: float = 60.0,
    *,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """POST chat completions and return cleaned response text."""
    text, _usage = chat_completion_raw(messages, settings, timeout_s=timeout_s, transport=transport)
    return text


def chat_completion_stream(
    messages: list[dict[str, str]],
    settings: dict[str, Any],
    *,
    timeout_s: float = 90.0,
    max_tokens: int | None = None,
    think: bool = False,
    transport: httpx.BaseTransport | None = None,
):
    """Streaming chat completion supporting all 4 protocols, stripping `<think>` blocks."""
    protocol = _provider_protocol(settings)
    url, headers, payload = _build_protocol_request(
        protocol,
        messages,
        settings,
        max_tokens=max_tokens,
        json_mode=False,
        think=think,
        stream=True,
    )
    usage: dict[str, Any] = {}
    think_filter = _ThinkStreamFilter()

    def _emit(raw_delta: str):
        filtered = think_filter.feed(raw_delta)
        if filtered:
            yield filtered, None

    if protocol == "openai_compatible" and transport is None:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            resp = _NO_REDIRECT_OPENER.open(req, timeout=timeout_s)
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"LLM 端点返回 HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM 端点不可达：{exc.reason}") from exc

        total_bytes = 0
        try:
            for raw in resp:
                total_bytes += len(raw)
                if total_bytes > _MAX_RESPONSE_BYTES:
                    raise RuntimeError(f"LLM 流式响应体超过上限（{_MAX_RESPONSE_BYTES} 字节）")
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data:
                    continue
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj.get("usage"), dict):
                    usage = obj["usage"]
                choices = obj.get("choices") or []
                if choices:
                    d = choices[0].get("delta") or {}
                    delta = d.get("content") or ""
                    if delta:
                        yield from _emit(delta)
        finally:
            resp.close()
        tail = think_filter.flush()
        if tail:
            yield tail, None
        yield "", usage
        return

    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        with (
            httpx.Client(**client_kwargs) as client,
            client.stream("POST", url, headers=headers, json=payload) as resp,
        ):
                if 300 <= resp.status_code < 400:
                    raise RuntimeError(f"LLM 请求禁止 HTTP 重定向（HTTP {resp.status_code}）")
                if resp.status_code >= 400:
                    detail = resp.read().decode("utf-8", errors="replace")[:300]
                    raise RuntimeError(f"LLM 端点返回 HTTP {resp.status_code}：{detail}")

                total_bytes = 0
                for line in resp.iter_lines():
                    total_bytes += len(line.encode("utf-8"))
                    if total_bytes > _MAX_RESPONSE_BYTES:
                        raise RuntimeError(f"LLM 流式响应体超过上限（{_MAX_RESPONSE_BYTES} 字节）")
                    text_line = line.strip()
                    if not text_line:
                        continue
                    if protocol == "ollama":
                        try:
                            obj = json.loads(text_line)
                        except json.JSONDecodeError:
                            continue
                        delta = str((obj.get("message") or {}).get("content") or "")
                        if delta:
                            yield from _emit(delta)
                        if obj.get("done"):
                            usage = {
                                "prompt_tokens": obj.get("prompt_eval_count", 0),
                                "completion_tokens": obj.get("eval_count", 0),
                            }
                            break
                        continue

                    if not text_line.startswith("data:"):
                        continue
                    data = text_line[5:].strip()
                    if not data or data == "[DONE]":
                        if data == "[DONE]":
                            break
                        continue
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue

                    if protocol == "anthropic":
                        ev_type = obj.get("type")
                        if ev_type == "content_block_delta":
                            delta_obj = obj.get("delta") or {}
                            if delta_obj.get("type") == "text_delta":
                                yield from _emit(str(delta_obj.get("text") or ""))
                        elif ev_type == "message_delta" and isinstance(obj.get("usage"), dict):
                            usage.update(obj["usage"])
                        elif ev_type == "message_start" and isinstance((obj.get("message") or {}).get("usage"), dict):
                            usage.update(obj["message"]["usage"])
                    elif protocol == "gemini":
                        cands = obj.get("candidates") or []
                        if cands:
                            parts = (cands[0].get("content") or {}).get("parts") or []
                            for p in parts:
                                if isinstance(p, dict) and not p.get("thought") and "text" in p:
                                    yield from _emit(str(p.get("text") or ""))
                        if isinstance(obj.get("usageMetadata"), dict):
                            usage = obj["usageMetadata"]
                    else:
                        if isinstance(obj.get("usage"), dict):
                            usage = obj["usage"]
                        choices = obj.get("choices") or []
                        if choices:
                            delta = str((choices[0].get("delta") or {}).get("content") or "")
                            if delta:
                                yield from _emit(delta)
    except httpx.RequestError as exc:
        raise RuntimeError(f"LLM 端点不可达：{exc}") from exc

    tail = think_filter.flush()
    if tail:
        yield tail, None
    yield "", usage


def deep_explain_block(block: dict[str, Any], scaffold: dict[str, Any]) -> str:
    """入口：未配置抛 LlmNotConfigured；其余异常以 RuntimeError 携带可读信息。"""
    settings = llm_settings()
    if settings is None:
        raise LlmNotConfigured(
            "未配置 LLM：请在右上角配置模型提供商，或设置 PLC_LLM_BASE_URL / PLC_LLM_API_KEY / PLC_LLM_MODEL / DEEPSEEK_API_KEY。"
        )
    text, _usage = chat_completion_raw(
        build_explain_prompt(block, scaffold), settings, timeout_s=60.0, max_tokens=1536
    )
    from gateway.app.services.plc import patch_dsl

    patch_dsl.assert_no_plc_code(text, field_path="deep_explain_block.output")
    return text
