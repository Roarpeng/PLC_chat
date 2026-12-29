"""AI 禁写代码硬门禁测试：严禁 AI 直接生成或修改 PLC 代码（SCL / LAD / XML）。

- 网关默认封禁存量 AI 直生 SCL 端点（/api/v1/plc/canvas/chat-ops 与 /api/v1/plc/canvas/fix-loop）；
- 蓝图工作台合成器（blueprint_synthesizer）与自然语言编辑（blueprint_nl）只能产出结构化蓝图操作或 YAML 文件映射，不能产出原始 SCL / XML。
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from gateway.app.config import get_settings
from gateway.app.main import app


def test_legacy_ai_codegen_endpoints_blocked_by_default(monkeypatch) -> None:
    get_settings.cache_clear()
    monkeypatch.delenv("RESEARCHOS_ALLOW_LEGACY_AI_CODEGEN", raising=False)
    client = TestClient(app)

    for path in ("/api/v1/plc/canvas/chat-ops", "/api/v1/plc/canvas/fix-loop"):
        resp = client.post(path, json={"project_id": "demo", "message": "修改逻辑"})
        assert resp.status_code == 403, f"{path} should return 403, got {resp.status_code}"
        body = resp.json()
        assert body["error"] == "ai_codegen_forbidden"


def test_blueprint_synthesizer_and_nl_only_emit_structured_blueprint(monkeypatch) -> None:
    from gateway.app.services.plc import blueprint_nl, blueprint_synthesizer

    dummy_settings = {"model": "test-model", "api_key": "sk-test"}

    # 1. 验证 blueprint_nl._llm_fallback 即使模型返回 update_block_scl 也不会放行原始 SCL
    monkeypatch.setattr(blueprint_nl, "llm_status", lambda: {"configured": True})
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy_settings)
    monkeypatch.setattr(
        blueprint_nl,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({"kind": "update_block_scl", "scl_text": 'FUNCTION_BLOCK "Evil" BEGIN END_FUNCTION_BLOCK'}),
            {},
        ),
    )
    res, info = blueprint_nl._llm_fallback(None, "修改步序", {"level": "project"})
    assert res is None
    assert "安全回退" in str(info.get("error", ""))

    # 2. 验证 _try_llm_repair 遇到任何原始 PLC 代码即整单拒绝；非 allowlist 路径也会被剥离
    monkeypatch.setattr(blueprint_synthesizer, "llm_settings", lambda: dummy_settings)
    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps(
                {
                    "generated/scl/evil.scl": 'FUNCTION_BLOCK "Evil" END_FUNCTION_BLOCK',
                    "generated/ob/Main.xml": "<Document/>",
                    "cell.yaml": "schema: cell/1",
                }
            ),
            {},
        ),
    )
    assert blueprint_synthesizer._try_llm_repair({"cell.yaml": "schema: cell/1"}, "err") is None

    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps(
                {
                    "generated/scl/evil.scl": "harmless text",
                    "stations/../evil.yaml": "schema: station/1",
                    "cell.yaml": "schema: cell/1",
                }
            ),
            {},
        ),
    )
    repaired = blueprint_synthesizer._try_llm_repair({"cell.yaml": "schema: cell/1"}, "err")
    assert repaired is not None
    assert set(repaired) == {"cell.yaml"}
    assert all(k == "cell.yaml" or k.startswith("stations/") for k in repaired)
    assert "FUNCTION_BLOCK" not in json.dumps(repaired)
