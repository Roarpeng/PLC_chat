"""Unit & contract tests for CrossProcessLock, multi-provider LLM store, CredMan/file vault, SSRF guard, 4 protocol adapters, and /api/v1/plc/llm/* router."""
from __future__ import annotations

import ctypes
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.app.config import get_settings
from gateway.app.routers import llm_config
from gateway.app.services.plc import (
    blueprint_nl,
    llm_explain,
    llm_providers,
    project_store,
)
from gateway.app.services.plc import (
    blueprint_projects as bp,
)
from gateway.app.services.plc.file_lock import CrossProcessLock


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCONTROL_CONFIG_DIR", str(tmp_path / "opencontrol_cfg"))
    monkeypatch.setenv("OPENCONTROL_SECRET_BACKEND", "file")
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "plc_work"))
    monkeypatch.delenv("RESEARCHOS_DISABLE_LLM", raising=False)
    for var in ("PLC_LLM_BASE_URL", "PLC_LLM_API_KEY", "PLC_LLM_MODEL", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _mount_llm_app() -> FastAPI:
    app = FastAPI()
    app.include_router(llm_config.router)
    return app


# ---------------------------------------------------------------- 1. CrossProcessLock & Store Locks


def test_cross_process_lock_reentrancy_threads_and_subprocess(tmp_path: Path) -> None:
    target = tmp_path / "shared_state.json"
    lock = CrossProcessLock(target, timeout=5.0)
    assert lock.lock_path == tmp_path / "shared_state.json.lock"

    # Same-thread reentrancy
    with lock:
        assert lock.lock_path.exists()
        with lock, CrossProcessLock(target, timeout=1.0):
            pass

    # Different-thread blocking=False contention
    entered = threading.Event()
    release_ev = threading.Event()
    other_results: list[bool] = []

    def holder() -> None:
        with CrossProcessLock(target):
            entered.set()
            release_ev.wait(timeout=5.0)

    t = threading.Thread(target=holder)
    t.start()
    assert entered.wait(timeout=2.0)

    def contester() -> None:
        other_results.append(CrossProcessLock(target).acquire(blocking=False))

    t2 = threading.Thread(target=contester)
    t2.start()
    t2.join(timeout=2.0)
    assert other_results == [False]
    release_ev.set()
    t.join(timeout=2.0)
    lk_manual = CrossProcessLock(target)
    assert lk_manual.acquire(blocking=False) is True
    lk_manual.release()

    # Concurrent multi-thread RMW counter integrity
    counter_file = tmp_path / "counter.txt"
    counter_file.write_text("0", encoding="utf-8")

    def worker() -> None:
        for _ in range(15):
            with CrossProcessLock(counter_file):
                val = int(counter_file.read_text(encoding="utf-8"))
                counter_file.write_text(str(val + 1), encoding="utf-8")

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=10.0)
    assert int(counter_file.read_text(encoding="utf-8")) == 60

    # Real cross-process contention via child Python process
    child_code = (
        "import sys, time; "
        "from pathlib import Path; "
        "from gateway.app.services.plc.file_lock import CrossProcessLock; "
        "lk = CrossProcessLock(Path(sys.argv[1]), timeout=5.0); "
        "lk.acquire(); "
        "print('LOCKED', flush=True); "
        "time.sleep(0.5); "
        "lk.release()"
    )
    plc_root = str(Path(__file__).resolve().parents[2])
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code, str(target)],
        cwd=plc_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline().strip()
        assert line == "LOCKED"
        assert CrossProcessLock(target).acquire(blocking=False) is False
        # Blocking acquire waits until child releases
        t0 = time.perf_counter()
        with CrossProcessLock(target, timeout=5.0):
            elapsed = time.perf_counter() - t0
            assert elapsed >= 0.1
    finally:
        proc.wait(timeout=5.0)
        assert proc.returncode == 0


def test_cross_process_lock_release_guard_and_store_delete_restore(tmp_path: Path) -> None:
    lock = CrossProcessLock(tmp_path / "x.json")
    with pytest.raises(RuntimeError, match="without matching acquire"):
        lock.release()

    # Project & blueprint delete/restore still succeed cleanly on Windows with CrossProcessLock
    proj = bp.create_project("锁测试工程")
    pid = proj["project_id"]
    assert project_store.get_project(pid) is not None
    assert bp.delete_project(pid)["deleted"] == pid
    assert bp.restore_project(pid)["restored"] is True


# ---------------------------------------------------------------- 2. Presets, CRUD, Masking & Vault


def test_presets_crud_masking_and_no_plaintext_on_disk(tmp_path: Path) -> None:
    presets = llm_providers.list_presets()
    assert len(presets) == 9
    assert {p["id"] for p in presets} == {
        "deepseek",
        "openai",
        "anthropic",
        "gemini",
        "qwen",
        "siliconflow",
        "ollama",
        "vllm",
        "custom_openai",
    }

    raw_secret = "sk-super-secret-value-9876"
    created = llm_providers.create_provider({
        "name": "My DeepSeek",
        "preset_id": "deepseek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "secret_mode": "keychain",
        "api_key": raw_secret,
        "is_active": True,
    })
    pid = created["id"]
    assert created["has_secret"] is True
    assert created["masked_key"] == "sk-****9876"
    assert "api_key" not in created
    assert raw_secret not in json.dumps(created)

    # Short keys mask to ****
    assert llm_providers.mask_api_key("short") == "****"
    assert llm_providers.mask_api_key("12345678") == "****"
    assert llm_providers.mask_api_key("abcdef123456") == "****3456"

    # Plaintext secret must NEVER appear inside llm_providers.json
    providers_raw = llm_providers.providers_file().read_text(encoding="utf-8")
    assert raw_secret not in providers_raw
    assert llm_providers.secrets_file().is_file()
    assert raw_secret in llm_providers.secrets_file().read_text(encoding="utf-8")

    # Update without api_key keeps existing secret intact
    updated = llm_providers.update_provider(pid, {"model": "deepseek-reasoner"})
    assert updated["model"] == "deepseek-reasoner"
    assert updated["has_secret"] is True
    assert updated["masked_key"] == "sk-****9876"

    # Env var mode reads from env without storing secret in secrets.json
    env_p = llm_providers.create_provider({
        "name": "Env OpenAI",
        "preset_id": "openai",
        "protocol": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "secret_mode": "env_var",
        "api_key_env": "TEST_OPENAI_CUSTOM_KEY",
    })
    assert env_p["has_secret"] is False
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("TEST_OPENAI_CUSTOM_KEY", "sk-env-key-4321")
        fetched = llm_providers.get_provider(env_p["id"])
        assert fetched["has_secret"] is True
        assert fetched["masked_key"] == "sk-****4321"
        assert "sk-env-key-4321" not in llm_providers.secrets_file().read_text(encoding="utf-8")

    # Delete removes metadata and secret
    llm_providers.delete_provider(pid)
    assert raw_secret not in llm_providers.secrets_file().read_text(encoding="utf-8")
    assert llm_providers.list_providers()["active_provider_id"] == ""


def test_credman_and_automatic_file_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENCONTROL_SECRET_BACKEND", raising=False)
    monkeypatch.setattr(llm_providers.os, "name", "nt")

    stored_blobs: dict[str, bytes] = {}
    calls: list[str] = []

    class FakeAdvapi32:
        class _Fn:
            def __init__(self, fn):
                self._fn = fn
                self.argtypes = None
                self.restype = None

            def __call__(self, *args):
                return self._fn(*args)

        def __init__(self, *, fail_write: bool = False):
            self.fail_write = fail_write
            self.CredWriteW = self._Fn(self._write)
            self.CredReadW = self._Fn(self._read)
            self.CredDeleteW = self._Fn(self._delete)
            self.CredFree = self._Fn(self._free)

        def _write(self, cred_ptr, _flags):
            calls.append("CredWriteW")
            if self.fail_write:
                return 0
            cred = cred_ptr._obj
            size = cred.CredentialBlobSize
            raw = ctypes.string_at(cred.CredentialBlob, size)
            stored_blobs[cred.TargetName] = raw
            self._last_buf = None
            return 1

        def _read(self, target_name, _ctype, _flags, pcred_out):
            calls.append("CredReadW")
            if target_name not in stored_blobs:
                return 0
            _, _CREDENTIALW = llm_providers._build_cred_structures()
            blob = stored_blobs[target_name]
            buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
            cred = _CREDENTIALW()
            cred.CredentialBlobSize = len(blob)
            cred.CredentialBlob = buf
            self._keepalive = (cred, buf)
            pcred_out._obj.contents = cred
            return 1

        def _delete(self, target_name, _ctype, _flags):
            calls.append("CredDeleteW")
            stored_blobs.pop(target_name, None)
            return 1

        def _free(self, _ptr):
            calls.append("CredFree")

    fake_adv = FakeAdvapi32(fail_write=False)
    monkeypatch.setattr(llm_providers, "_advapi32", lambda: fake_adv)

    backend = llm_providers.store_secret("p1", "sk-credman-1234")
    assert backend == "keychain"
    assert "openControl:llm:p1" in stored_blobs
    assert llm_providers.get_secret("p1") == "sk-credman-1234"
    assert "CredWriteW" in calls and "CredReadW" in calls and "CredFree" in calls
    llm_providers.delete_secret("p1")
    assert "CredDeleteW" in calls

    # When CredWriteW fails, automatically fall back to 0o600 secrets.json
    failing_adv = FakeAdvapi32(fail_write=True)
    monkeypatch.setattr(llm_providers, "_advapi32", lambda: failing_adv)
    backend2 = llm_providers.store_secret("p2", "sk-fallback-9999")
    assert backend2 == "file"
    assert llm_providers.get_secret("p2") == "sk-fallback-9999"


# ---------------------------------------------------------------- 3. SSRF Validator


def test_ssrf_url_validation_and_lan_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    # Always allowed: loopback
    assert llm_providers.validate_provider_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert llm_providers.validate_provider_url("http://[::1]:11434/v1") == "http://[::1]:11434/v1"
    assert llm_providers.validate_provider_url("http://localhost:1234/v1") == "http://localhost:1234/v1"

    # Always rejected (even with allow_lan=True)
    for bad in (
        "file:///etc/passwd",
        "ftp://api.openai.com/v1",
        "https://user:pass@api.openai.com/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://100.100.100.200/latest/meta-data",
        "http://[fd00:ec2::254]/latest/meta-data",
        "http://0.0.0.0:8000/v1",
        "http://224.0.0.1:8000/v1",
        "http://metadata.google.internal/computeMetadata/v1",
    ):
        with pytest.raises(ValueError):
            llm_providers.validate_provider_url(bad, allow_lan=True)

    # Private / RFC1918 blocked by default, allowed when allow_lan=True
    for lan_url in (
        "http://10.0.0.5:11434",
        "http://172.16.10.20:8000/v1",
        "http://192.168.1.88:11434",
        "http://[fc00::10]:8000/v1",
    ):
        with pytest.raises(ValueError, match="内网"):
            llm_providers.validate_provider_url(lan_url, allow_lan=False)
        assert llm_providers.validate_provider_url(lan_url, allow_lan=True)

    # DNS resolution SSRF check
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))],
    )
    with pytest.raises(ValueError, match="元数据"):
        llm_providers.validate_provider_url("https://rebind.evil.test/v1", allow_lan=True)


# ---------------------------------------------------------------- 4. Role Bindings, llm_settings, llm_status & 4 Protocols


def test_role_bindings_and_blueprint_nl_status(monkeypatch: pytest.MonkeyPatch) -> None:
    deepseek = llm_providers.create_provider({
        "name": "DeepSeek Main",
        "preset_id": "deepseek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "secret_mode": "keychain",
        "api_key": "sk-deepseek-1111",
        "is_active": True,
    })
    ollama = llm_providers.create_provider({
        "name": "Local Ollama",
        "preset_id": "ollama",
        "protocol": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "model": "qwen2.5:14b",
        "secret_mode": "none",
        "role_bindings": ["fast"],
    })
    claude = llm_providers.create_provider({
        "name": "Claude Reasoning",
        "preset_id": "anthropic",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model": "claude-sonnet-4-20250514",
        "secret_mode": "keychain",
        "api_key": "sk-ant-22223333",
        "role_bindings": ["reasoning"],
    })

    s_def = llm_explain.llm_settings(role="default")
    s_fast = llm_explain.llm_settings(role="fast")
    s_reason = llm_explain.llm_settings(role="reasoning")
    assert s_def is not None and s_def["provider_id"] == deepseek["id"]
    assert s_fast is not None and s_fast["provider_id"] == ollama["id"] and s_fast["api_key"] == ""
    assert s_reason is not None and s_reason["provider_id"] == claude["id"]

    status = blueprint_nl.llm_status()
    assert status["configured"] is True
    assert status["provider_id"] == deepseek["id"]
    assert status["provider_type"] == "openai_compatible"
    assert status["preset_id"] == "deepseek"
    assert status["has_secret"] is True
    assert status["masked_key"] == "sk-****1111"
    assert "sk-deepseek-1111" not in json.dumps(status)
    assert status["role_bindings"] == {
        "default": deepseek["id"],
        "fast": ollama["id"],
        "reasoning": claude["id"],
    }

    # RESEARCHOS_DISABLE_LLM=1 still disables llm_settings() unless ignore_disable=True
    monkeypatch.setenv("RESEARCHOS_DISABLE_LLM", "1")
    assert llm_explain.llm_settings() is None
    assert llm_explain.llm_settings(ignore_disable=True) is not None
    disabled_status = blueprint_nl.llm_status()
    assert disabled_status["configured"] is False
    assert disabled_status["has_secret"] is False

    # Explicit PLC_LLM_* env overrides provider config
    monkeypatch.delenv("RESEARCHOS_DISABLE_LLM")
    monkeypatch.setenv("PLC_LLM_BASE_URL", "https://override.example.com/v1")
    monkeypatch.setenv("PLC_LLM_API_KEY", "sk-override-9999")
    monkeypatch.setenv("PLC_LLM_MODEL", "override-model")
    ov = llm_explain.llm_settings()
    assert ov is not None and ov["model"] == "override-model" and ov["base_url"] == "https://override.example.com/v1"


def test_four_protocol_adapters_think_and_fence_stripping() -> None:
    captured: list[tuple[str, dict[str, str], dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append((str(request.url), dict(request.headers), body))
        url = str(request.url)
        if url.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "<think>internal thought</think>\n```json\n{\"ok\": 1}\n```"}}],
                    "usage": {"total_tokens": 12},
                },
            )
        if url.endswith("/v1/messages"):
            return httpx.Response(
                200,
                json={
                    "content": [
                        {"type": "thinking", "thinking": "hidden"},
                        {"type": "text", "text": "```json\n{\"ok\": 2}\n```"},
                    ],
                    "usage": {"input_tokens": 5, "output_tokens": 7},
                },
            )
        if ":generateContent" in url:
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": "<think>plan</think>{\"ok\": 3}"}]}}],
                    "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 6, "totalTokenCount": 10},
                },
            )
        if url.endswith("/api/chat"):
            return httpx.Response(
                200,
                json={
                    "message": {"content": "<think>hmm</think>\n{\"ok\": 4}"},
                    "prompt_eval_count": 3,
                    "eval_count": 4,
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]

    t1, _ = llm_explain.chat_completion_raw(
        msgs,
        {"protocol": "openai_compatible", "base_url": "https://api.openai.com/v1", "api_key": "k1", "model": "gpt-4o-mini"},
        json_mode=True,
        transport=transport,
    )
    assert json.loads(t1) == {"ok": 1}

    t2, u2 = llm_explain.chat_completion_raw(
        msgs,
        {"protocol": "anthropic", "base_url": "https://api.anthropic.com", "api_key": "k2", "model": "claude-sonnet-4-20250514"},
        json_mode=True,
        transport=transport,
    )
    assert json.loads(t2) == {"ok": 2}
    assert u2["prompt_tokens"] == 5

    t3, u3 = llm_explain.chat_completion_raw(
        msgs,
        {"protocol": "gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta", "api_key": "k3", "model": "gemini-2.5-flash"},
        json_mode=True,
        transport=transport,
    )
    assert json.loads(t3) == {"ok": 3}
    assert u3["total_tokens"] == 10

    t4, _ = llm_explain.chat_completion_raw(
        msgs,
        {"protocol": "ollama", "base_url": "http://127.0.0.1:11434/v1", "api_key": "", "model": "qwen2.5:14b"},
        json_mode=True,
        transport=transport,
    )
    assert json.loads(t4) == {"ok": 4}

    assert captured[1][0] == "https://api.anthropic.com/v1/messages"
    assert captured[1][1]["x-api-key"] == "k2"
    assert captured[1][2]["system"].startswith("sys")
    assert captured[2][0] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    assert captured[2][1]["x-goog-api-key"] == "k3"
    assert captured[3][0] == "http://127.0.0.1:11434/api/chat"
    assert captured[3][2]["format"] == "json"


def test_streaming_strips_split_think_tags_and_blocks_redirects() -> None:
    sse_payload = (
        b'data: {"choices":[{"delta":{"content":"<thi"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"nk>secret reason</thi"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"nk>Hello "}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"World"}}],"usage":{"total_tokens":8}}\n\n'
        b"data: [DONE]\n\n"
    )

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, content=sse_payload, headers={"content-type": "text/event-stream"})
    )
    chunks = list(
        llm_explain.chat_completion_stream(
            [{"role": "user", "content": "hi"}],
            {"protocol": "openai_compatible", "base_url": "https://api.openai.com/v1", "api_key": "k", "model": "m"},
            transport=transport,
        )
    )
    text_out = "".join(c for c, _ in chunks)
    assert text_out == "Hello World"
    assert chunks[-1][1] == {"total_tokens": 8}

    # Redirects are blocked even with follow_redirects=False
    redirect_transport = httpx.MockTransport(
        lambda _req: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    )
    with pytest.raises(RuntimeError, match="重定向"):
        llm_explain.chat_completion_raw(
            [{"role": "user", "content": "hi"}],
            {"protocol": "anthropic", "base_url": "https://api.anthropic.com", "api_key": "k", "model": "m"},
            transport=redirect_transport,
        )


# ---------------------------------------------------------------- 5. /api/v1/plc/llm/* Router & Auth Guard


def test_llm_router_crud_discover_test_and_access_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _mount_llm_app()
    client = TestClient(app)

    # 1. Presets
    presets_resp = client.get("/api/v1/plc/llm/presets")
    assert presets_resp.status_code == 200
    assert len(presets_resp.json()["data"]["presets"]) == 9

    # 2. Create, list, update, activate
    raw_key = "sk-router-test-key-5678"
    create_resp = client.post(
        "/api/v1/plc/llm/providers",
        json={
            "name": "DeepSeek Prod",
            "preset_id": "deepseek",
            "protocol": "openai_compatible",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "secret_mode": "keychain",
            "api_key": raw_key,
        },
    )
    assert create_resp.status_code == 200
    body = create_resp.json()
    assert body["ok"] is True
    pid = body["data"]["provider"]["id"]
    assert body["data"]["provider"]["masked_key"] == "sk-****5678"
    assert raw_key not in create_resp.text

    # SSRF rejected with 422
    ssrf_resp = client.post(
        "/api/v1/plc/llm/providers",
        json={
            "name": "Evil Metadata",
            "protocol": "openai_compatible",
            "base_url": "http://169.254.169.254/latest",
            "model": "x",
            "secret_mode": "none",
            "allow_lan": True,
        },
    )
    assert ssrf_resp.status_code == 422

    # Activate + role bindings
    act_resp = client.post(
        f"/api/v1/plc/llm/providers/{pid}/activate",
        json={"roles": ["default", "reasoning"]},
    )
    assert act_resp.status_code == 200
    assert act_resp.json()["data"]["active_provider_id"] == pid
    assert act_resp.json()["data"]["role_bindings"]["reasoning"] == pid

    # Update keeping existing secret
    upd_resp = client.put(
        f"/api/v1/plc/llm/providers/{pid}",
        json={"model": "deepseek-reasoner"},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["data"]["provider"]["model"] == "deepseek-reasoner"
    assert upd_resp.json()["data"]["provider"]["has_secret"] is True
    assert upd_resp.json()["data"]["provider"]["masked_key"] == "sk-****5678"

    # Discover models & test connection via mocked httpx.Client
    class FakeHttpxClient:
        def __init__(self, *args, **kwargs):
            assert kwargs.get("follow_redirects") is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            assert headers and headers.get("Authorization") == f"Bearer {raw_key}"
            return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})

        def post(self, url, headers=None, json=None):
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '<think>ok</think>```json\n{"pong": true}\n```'}}]},
            )

    monkeypatch.setattr(llm_providers.httpx, "Client", FakeHttpxClient)
    monkeypatch.setattr(llm_explain.httpx, "Client", FakeHttpxClient)

    disc_resp = client.post("/api/v1/plc/llm/providers/discover-models", json={"provider_id": pid})
    assert disc_resp.status_code == 200
    assert disc_resp.json()["data"]["models"] == ["deepseek-chat", "deepseek-reasoner"]

    test_resp = client.post("/api/v1/plc/llm/providers/test", json={"provider_id": pid})
    assert test_resp.status_code == 200
    assert test_resp.json()["data"]["ok"] is True
    assert test_resp.json()["data"]["reachable"] is True
    assert test_resp.json()["data"]["connected"] is True
    assert test_resp.json()["data"]["json_mode_ok"] is True

    # Activate with list-shaped role_bindings (UI contract)
    act_list = client.post(
        f"/api/v1/plc/llm/providers/{pid}/activate",
        json={"role_bindings": ["default", "fast"]},
    )
    assert act_list.status_code == 200
    assert act_list.json()["data"]["role_bindings"]["fast"] == pid

    # Delete
    del_resp = client.delete(f"/api/v1/plc/llm/providers/{pid}")
    assert del_resp.status_code == 200
    assert client.get("/api/v1/plc/llm/providers").json()["data"]["providers"] == []

    # 3. Non-loopback access guard: 403 without x-api-key, 200 with valid x-api-key
    class RemoteClientWrapper:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope = dict(scope, client=("203.0.113.50", 12345))
            await self.inner(scope, receive, send)

    remote_client = TestClient(RemoteClientWrapper(app))
    assert remote_client.get("/api/v1/plc/llm/providers").status_code == 403
    assert remote_client.post("/api/v1/plc/llm/providers", json={"name": "x", "base_url": "https://api.openai.com/v1"}).status_code == 403
    assert remote_client.get(
        "/api/v1/plc/llm/providers",
        headers={"x-api-key": get_settings().dev_api_key},
    ).status_code == 200
