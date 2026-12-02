"""The web editor must compile a snapshot before it can change the live YAML."""
from __future__ import annotations

import shutil
from concurrent.futures import Future
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import station_workspace as svc


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    source = Path(__file__).resolve().parents[3] / "af-workspace"
    target = tmp_path / "af-workspace"
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("generated", ".studio"))
    monkeypatch.setattr(svc, "ROOT", target)
    return TestClient(app)


def test_preview_edits_real_station_and_save_with_revision_guard(client: TestClient) -> None:
    initial = client.get("/api/v1/plc/af-workspace").json()["data"]
    files = initial["files"]
    files["stations/ST60.yaml"] = files["stations/ST60.yaml"].replace("name: 读取任务", "name: 读取新任务", 1)
    preview = client.post("/api/v1/plc/af-workspace/preview", json={"files": files})
    assert preview.status_code == 200
    result = preview.json()["data"]
    assert result["spec_hash"] != initial["spec_hash"]
    assert "读取新任务" in result["scl"]["generated/scl/33_U1Em1_ST60_Sequence.scl"]
    assert "读取任务" in (svc.ROOT / "stations/ST60.yaml").read_text(encoding="utf-8")

    saved = client.post("/api/v1/plc/af-workspace/save", json={
        "files": files, "expected_hash": initial["spec_hash"],
    })
    assert saved.status_code == 200
    assert saved.json()["data"]["spec_hash"] == result["spec_hash"]
    assert "读取新任务" in (svc.ROOT / "stations/ST60.yaml").read_text(encoding="utf-8")
    assert (svc.ROOT / "generated/manifest.json").is_file()

    conflict = client.post("/api/v1/plc/af-workspace/save", json={
        "files": files, "expected_hash": initial["spec_hash"],
    })
    assert conflict.status_code == 409


def test_bad_input_never_writes_workspace(client: TestClient) -> None:
    initial = client.get("/api/v1/plc/af-workspace").json()["data"]
    files = initial["files"]
    files["stations/ST60.yaml"] = "schema: station/1\nsteps: ["
    result = client.post("/api/v1/plc/af-workspace/save", json={
        "files": files, "expected_hash": initial["spec_hash"],
    })
    assert result.status_code == 422
    assert client.get("/api/v1/plc/af-workspace").json()["data"]["spec_hash"] == initial["spec_hash"]
    files["../escape.yaml"] = "x"
    assert client.post("/api/v1/plc/af-workspace/preview", json={"files": files}).status_code == 422


def test_native_failure_receipt_is_failed_job(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    job: Future[dict] = Future()
    job.set_result({"receipt": {"ok": False, "error": "TIA access timed out"}, "output": "temp"})
    monkeypatch.setitem(svc._native_jobs, "failed-native", job)
    result = client.get("/api/v1/plc/af-workspace/native/failed-native")
    assert result.status_code == 200
    data = result.json()["data"]
    assert data["state"] == "failed"
    assert data["error"] == "TIA access timed out"
    assert data["receipt"]["ok"] is False


def test_proposal_preserves_comments_and_versions_survive_reload(client: TestClient) -> None:
    initial = client.get("/api/v1/plc/af-workspace").json()["data"]
    proposal = client.post("/api/v1/plc/af-workspace/propose", json={
        "files": initial["files"], "station": "ST60", "step": 53,
        "prompt": "完成信号要连续保持半秒才允许续作",
    })
    assert proposal.status_code == 200, proposal.text
    result = proposal.json()["data"]
    assert result["kind"] == "proposal"
    assert result["changes"][0]["after"] == 500
    assert result["base_hash"] == initial["spec_hash"]
    assert "# ============" in result["files"]["stations/ST60.yaml"]
    candidate = next(s for s in result["preview"]["project"]["stations"][0]["steps"] if s["step"] == 53)
    assert candidate["stable_ms"] == 500
    assert client.get("/api/v1/plc/af-workspace").json()["data"]["spec_hash"] == initial["spec_hash"]
    saved = client.post("/api/v1/plc/af-workspace/save", json={
        "files": result["files"], "expected_hash": initial["spec_hash"], "label": "步骤 53 确认时间",
    })
    assert saved.status_code == 200
    versions = client.get("/api/v1/plc/af-workspace/versions").json()["data"]["versions"]
    assert len(versions) == 2
    restored = client.get(f"/api/v1/plc/af-workspace/versions/{initial['spec_hash']}").json()["data"]
    assert restored["files"] == initial["files"]


def test_step_patch_can_add_field_to_flow_style_and_clarifies_unknown_request(client: TestClient) -> None:
    files = client.get("/api/v1/plc/af-workspace").json()["data"]["files"]
    result = client.post("/api/v1/plc/af-workspace/propose", json={
        "files": files, "station": "ST60", "step": 52, "changes": {"stable_ms": 200},
    })
    assert result.status_code == 200, result.text
    value = result.json()["data"]
    step = next(s for s in value["preview"]["project"]["stations"][0]["steps"] if s["step"] == 52)
    assert step["stable_ms"] == 200
    unknown = client.post("/api/v1/plc/af-workspace/propose", json={
        "files": files, "station": "ST60", "step": 53, "prompt": "所有换电都改一下",
    })
    assert unknown.json()["data"]["kind"] == "clarify"


def test_persistent_native_job_download_and_restart_failure(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib
    import os

    folder = svc.ROOT / ".studio" / "jobs" / "persisted"
    folder.mkdir(parents=True)
    archive = folder / "test.zap19"
    archive.write_bytes(b"test-native-artifact")
    svc._write_record(folder / "job.json", {
        "job_id": "persisted", "state": "done", "spec_hash": "a" * 64,
        "receipt": {"ok": True, "archive": str(archive),
                    "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest()},
    })
    monkeypatch.setattr(svc, "_native_jobs", {})
    assert client.get("/api/v1/plc/af-workspace/native/persisted").json()["data"]["state"] == "done"
    assert client.get("/api/v1/plc/af-workspace/native/persisted/archive").content == archive.read_bytes()
    archive.write_bytes(b"corrupt")
    assert client.get("/api/v1/plc/af-workspace/native/persisted/archive").status_code == 409
    svc._write_record(folder / "job.json", {"job_id": "persisted", "state": "running", "owner_pid": os.getpid() + 1})
    assert client.get("/api/v1/plc/af-workspace/native/persisted").json()["data"]["state"] == "failed"


def test_block_style_new_field_preserves_valid_yaml(client: TestClient) -> None:
    files = client.get("/api/v1/plc/af-workspace").json()["data"]["files"]
    result = client.post("/api/v1/plc/af-workspace/propose", json={
        "files": files, "station": "ST60", "step": 31, "changes": {"stable_ms": 400},
    })
    assert result.status_code == 200, result.text
    steps = result.json()["data"]["preview"]["project"]["stations"][0]["steps"]
    assert next(step for step in steps if step["step"] == 31)["stable_ms"] == 400


def test_failed_save_restores_yaml_and_generated_files(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    initial = client.get("/api/v1/plc/af-workspace").json()["data"]
    folder = svc.ROOT / "generated"
    folder.mkdir()
    (folder / "source.scl").write_text("original", encoding="utf-8")
    changed = dict(initial["files"])
    changed["stations/ST60.yaml"] = changed["stations/ST60.yaml"].replace("name: 读取任务", "name: 新任务", 1)

    def failed_build(_root):
        (folder / "source.scl").write_text("partial", encoding="utf-8")
        raise OSError("disk error")

    monkeypatch.setattr(svc, "build", failed_build)
    with pytest.raises(OSError, match="disk error"):
        svc.save(changed, initial["spec_hash"])
    assert svc.read_workspace()["files"] == initial["files"]
    assert (folder / "source.scl").read_text(encoding="utf-8") == "original"
