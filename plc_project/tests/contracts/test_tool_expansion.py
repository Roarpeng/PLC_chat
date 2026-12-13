"""W01: run against temporary copies, never mutate the reference tool cell."""

import pytest

from gateway.app.services.plc import blueprint_projects as bp
from plc_engine.af.station.build import compile_workspace
from plc_engine.af.station.replay import replay_scenario
from plc_engine.af.station.spec import SpecError, Workspace


@pytest.fixture
def cell(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project = bp.create_project("扩展评审", source="kuka")
    pid = project["project_id"]
    cid = bp.create_conversation(pid, "扩展范围")["id"]
    return pid, cid, project["spec_hash"]


@pytest.mark.parametrize("prompt", ["再加一个工具位", "帮我把三个工具存放工位增加到四个", "新增第四把工具", "工具休息工位从3个扩展到4个"])
def test_capacity_review_is_local_and_reversible(cell, prompt, monkeypatch):
    pid, cid, base = cell
    before = bp.read_project(pid)
    monkeypatch.setattr(bp.blueprint_nl, "resolve_nl_intent", lambda *a, **kw: pytest.fail("unexpected LLM path"))
    result = bp.propose(*cell, {"kind": "nl", "prompt": prompt, "require_llm": True})
    assert result["kind"] == "clarify"
    review = result["review"]
    assert review["station"] == "ST60" and review["step"] == 11
    assert review["base_hash"] == base
    position, selection, identity = review["findings"]
    assert "作业位" in position["detail"] and "站号 4" in position["detail"]
    assert "大于 3" in selection["detail"] and "识别针" in identity["detail"]
    other = bp.create_conversation(pid, "独立对话")["id"]
    with pytest.raises(SpecError):
        bp.propose(pid, other, base, {"kind": "review_scope", "choice": "tool"})
    for scope, question in [("position", "选位"), ("tool", "编码表")]:
        answer = bp.propose(*cell, {"kind": "review_scope", "choice": scope})
        assert question in answer["questions"][0]
        assert bp.conversation(pid, cid)["capacity_review"]["review"]["scope"] == scope
    bp.propose(*cell, {"kind": "close_review"})
    assert "capacity_review" not in bp.conversation(pid, cid)
    assert not bp.conversation(pid, cid)["drafts"]
    after = bp.read_project(pid)
    for field in ["files", "spec_hash", "source_sha256"]:
        assert before[field] == after[field]
    assert before["files"]["stations/ST60.yaml"] == (bp._KUKA / "stations/ST60.yaml").read_text(encoding="utf-8")


def test_never_assume_the_sample_values(cell):
    files = bp.read_project(cell[0])["files"]
    files["cell.yaml"] = files["cell.yaml"].replace("4: 作业位", "4: 视觉检测位")
    path = "stations/ST60.yaml"
    files[path] = files[path].replace("ToolNo > 3", "ToolNo > 2")
    project = bp.create_project("不同配置", source="yaml", files=files)
    pid = project["project_id"]
    cid = bp.create_conversation(pid, "核对")["id"]
    result = bp.propose(pid, cid, project["spec_hash"], {"kind": "nl", "prompt": "再加一个工具位"})
    assert "视觉检测位" in result["review"]["findings"][0]["detail"]
    assert "大于 2" in result["review"]["findings"][1]["detail"]


def test_w01_review_matches_the_actual_tool_guard(cell):
    files = bp.read_project(cell[0])["files"]
    ws = Workspace.from_files(files)
    baseline = compile_workspace(ws)["manifest"]
    assert baseline == compile_workspace(Workspace.from_files(files))["manifest"]
    assert baseline["spec_hash"] == cell[2]
    # Hold all other inputs identical. Only the fourth tool should fault.
    for tool in (3, 4):
        trace = replay_scenario(ws, "ST60", [
            {"dt_ms": 100, "host": {"TaskNo": 7, "JobNo": 5, "ToolNo": tool, "Start": n == 0},
             "status": {"Robot.CanAccept": True, "Batt.ParamError": False, "Batt.LowBattery": False}}
            for n in range(4)
        ])["trace"]
        assert [item["step"] for item in trace[:3]] == [10, 10, 11]
        assert (trace[-1]["step"] == 999) == (tool == 4)
        if tool == 4:
            assert trace[-1]["alarm"] == "任务/数据非法"


@pytest.mark.parametrize("prompt", ["给工具位增加一个传感器", "增加工具位的传感器", "修改工具位等待时间"])
def test_other_edits_still_use_normal_intent_gate(cell, monkeypatch, prompt):
    monkeypatch.setattr(bp.blueprint_nl, "llm_settings", lambda: None)
    result = bp.propose(*cell, {"kind": "nl", "prompt": prompt, "require_llm": True})
    assert result["kind"] == "llm_required"
